"""The CSV in which people grade translations without knowing which model wrote them."""

import csv
import hashlib
import io
import json
import random
import re
from collections.abc import Iterable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from src.translation.schema import TranslatedPair

# The apostrophes are part of the match, so that text which already starts with one survives the round trip.
_FORMULA = re.compile(r"'*[=+\-@]")
_GRADES = {"yes": True, "no": False}


class GradingItem(BaseModel):
    """One translation to grade, with its English source."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pair_id: str
    question_english: str
    answer_english: str
    question_vietnamese: str
    answer_vietnamese: str


class Grade(BaseModel):
    """What one person decided about one translation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: str
    has_error: StrictBool
    note: str | None


_COLUMNS = ("item_id", *GradingItem.model_fields, "has_error", "note")


def build_item_id(item: GradingItem | TranslatedPair) -> str:
    """Identify a translation of a pair, whichever model wrote it."""
    content = json.dumps([item.pair_id, item.question_vietnamese, item.answer_vietnamese], ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


def export_grading_sheet(items: Iterable[GradingItem], path: Path, *, seed: int) -> int:
    """Write each distinct translation once, in seeded random order, with empty grade columns.

    Returns:
        The number of rows written.

    Raises:
        FileExistsError: `path` exists. It can hold grades.
    """
    unique = {build_item_id(item): item for item in items}
    item_ids = sorted(unique)
    random.Random(seed).shuffle(item_ids)
    # The BOM makes Excel read Vietnamese correctly.
    with path.open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(_COLUMNS)
        for item_id in item_ids:
            texts = [_neutralize(value) for value in unique[item_id].model_dump().values()]
            writer.writerow((item_id, *texts, "", ""))
    return len(item_ids)


def load_grades(path: Path, expected_items: Iterable[GradingItem]) -> dict[str, Grade]:
    """Read a completed sheet that holds exactly one grade for each expected translation.

    Returns:
        Grades keyed by item ID.

    Raises:
        ValueError: A grade is missing, extra, duplicate, blank or unknown, or the text of a row changed.
            The message names the row as a spreadsheet numbers it.
    """
    expected = {build_item_id(item): item for item in expected_items}
    grades: dict[str, Grade] = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, restval="")
        if missing := [column for column in _COLUMNS if column not in (reader.fieldnames or ())]:
            raise ValueError(f"Missing columns {', '.join(missing)} in {path}")
        for number, row in enumerate(reader, start=2):
            # A spreadsheet can save empty rows below the data.
            if not any(row[column].strip() for column in _COLUMNS):
                continue
            item_id = row["item_id"]
            if item_id not in expected:
                raise ValueError(f"Row {number}: unknown item {item_id!r} in {path}")
            if item_id in grades:
                raise ValueError(f"Row {number}: duplicate item {item_id} in {path}")
            for column, value in expected[item_id].model_dump().items():
                if _read_text(row[column]) != value.replace("\r\n", "\n"):
                    raise ValueError(f"Row {number}: changed {column} in {path}")
            answer = row["has_error"].strip()
            if not answer:
                raise ValueError(f"Row {number}: blank has_error in {path}")
            has_error = _GRADES.get(answer.casefold())
            if has_error is None:
                raise ValueError(f"Row {number}: has_error must be yes or no, not {answer!r} in {path}")
            note = _read_text(row["note"]).strip() or None
            grades[item_id] = Grade(item_id=item_id, has_error=has_error, note=note)
    if ungraded := [item for item_id, item in expected.items() if item_id not in grades]:
        raise ValueError(f"Missing grade for pair {ungraded[0].pair_id} ({len(ungraded)} missing) in {path}")
    return grades


def _neutralize(value: str) -> str:
    """Stop a spreadsheet from running a cell as a formula."""
    return f"'{value}" if _FORMULA.match(value) else value


def _read_text(cell: str) -> str:
    """Undo `_neutralize`, and the line endings that a spreadsheet can change."""
    if cell.startswith("'") and _FORMULA.match(cell):
        cell = cell[1:]
    return cell.replace("\r\n", "\n")


class BlindItem(GradingItem):
    item_id: str
    has_error: bool | None
    note: str | None


class BlindSheet(BaseModel):
    path: Path = Field(exclude=True)
    revision: str
    items: list[BlindItem]

    @classmethod
    def read(cls, path: Path) -> "BlindSheet":
        """Read only the columns that a grader can see."""
        content = path.read_bytes()
        rows = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""))
        if tuple(rows.fieldnames or ()) != _COLUMNS:
            raise ValueError("Check the grading sheet columns.")
        items = []
        for row in rows:
            if None in row or None in row.values():
                raise ValueError("Check the grading sheet row length.")
            answer = row["has_error"].strip().casefold()
            if answer and answer not in _GRADES:
                raise ValueError("Use yes or no in the grading sheet.")
            item = BlindItem(
                **{name: _read_text(row[name]) for name in GradingItem.model_fields},
                item_id=row["item_id"],
                has_error=_GRADES[answer] if answer else None,
                note=_read_text(row["note"]) or None,
            )
            if build_item_id(item) != item.item_id:
                raise ValueError("The grading sheet has changed text.")
            items.append(item)
        revision = hashlib.sha256(path.name.encode() + content).hexdigest()
        if not items or len({item.item_id for item in items}) != len(items):
            raise ValueError("The grading sheet is empty or contains duplicate items.")
        return cls(path=path, revision=revision, items=items)

    def save(self, grades: list[Grade]) -> None:
        """Keep the original order and text. Replace the sheet only after every item has a grade."""
        by_id = {grade.item_id: grade for grade in grades}
        if len(grades) != len(by_id) or by_id.keys() != {item.item_id for item in self.items}:
            raise ValueError("Give each translation exactly one grade.")
        temporary = self.path.with_suffix(".tmp")
        try:
            with temporary.open("w", encoding="utf-8-sig", newline="") as file:
                writer = csv.writer(file)
                writer.writerow(_COLUMNS)
                for item in self.items:
                    grade = by_id[item.item_id]
                    texts = [_neutralize(getattr(item, name)) for name in GradingItem.model_fields]
                    writer.writerow(
                        (item.item_id, *texts, "yes" if grade.has_error else "no", _neutralize(grade.note or ""))
                    )
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
