"""Exports the unique English training questions as a table for translators to fill in."""

import csv
import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class SourceColumns(BaseModel):
    """Column names in the English question and answer file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    split: str
    question: str
    question_category: str
    answer: str


class TableColumns(BaseModel):
    """Column names in the exported table, declared in output order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str
    question_category: str
    train_pair_count: str
    unique_answer_count: str
    translation: str


class QuestionTableSettings(BaseModel):
    """The `question_table` section of the pipeline config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_columns: SourceColumns
    table_columns: TableColumns


@dataclass(frozen=True, slots=True)
class QuestionGroup:
    """One unique training question and category with its training counts."""

    question: str
    question_category: str
    train_pair_count: int
    unique_answer_count: int


def group_train_questions(rows: Iterable[Mapping[str, str]], columns: SourceColumns) -> list[QuestionGroup]:
    """Groups `train` rows by verbatim question and category, sorted for translators.

    Args:
        rows: Question and answer rows keyed by column name.
        columns: Names of the columns to read from each row.

    Returns:
        Question groups ordered by training pair count descending, then question, then category.
    """
    answer_counts_by_group: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for row in rows:
        if row[columns.split] != "train":
            continue
        group_key = (row[columns.question], row[columns.question_category])
        answer_counts_by_group[group_key][row[columns.answer]] += 1

    groups = [
        QuestionGroup(
            question=question,
            question_category=question_category,
            train_pair_count=answer_counts.total(),
            unique_answer_count=len(answer_counts),
        )
        for (question, question_category), answer_counts in answer_counts_by_group.items()
    ]
    return sorted(
        groups,
        key=lambda group: (-group.train_pair_count, group.question, group.question_category),
    )


def export_question_table(
    source_path: Path, release_id: str, output_directory: Path, settings: QuestionTableSettings
) -> None:
    """Writes `questions.csv` and `manifest.json` for the `train` split of an English question and answer file.

    Questions are grouped by their verbatim text and category, and sorted by number of pairs, question and category.

    Args:
        source_path: CSV file with the columns named in `settings.source_columns`.
        release_id: Identifier of the dataset release, recorded in the manifest.
        output_directory: Existing directory that receives both files.
        settings: Column names of the source file and of the exported table.

    Raises:
        FileExistsError: Either output file is already in `output_directory`.
        ValueError: The input lacks a required column.
    """
    table_path = output_directory / "questions.csv"
    manifest_path = output_directory / "manifest.json"
    # A table may already hold translations, so refuse before doing any work.
    for path in (table_path, manifest_path):
        if path.exists():
            raise FileExistsError(f"output already exists: {path}")

    groups = group_train_questions(_read_rows(source_path, settings.source_columns), settings.source_columns)
    manifest = {
        "release_id": release_id,
        "source_sha256": _sha256_file(source_path),
        "train_pairs": sum(group.train_pair_count for group in groups),
        "question_groups": len(groups),
    }

    _write_question_table(table_path, groups, settings.table_columns)
    # Written last, so that a manifest means the table is complete.
    with manifest_path.open("x", encoding="utf-8") as file:
        json.dump(manifest, file, indent=2)


def _read_rows(source_path: Path, columns: SourceColumns) -> Iterator[dict[str, str]]:
    """Yields the rows of the source file, with an empty string for a field that a short row lacks.

    Args:
        source_path: CSV file to read.
        columns: Names of the columns that must be present.

    Yields:
        One mapping per CSV row.

    Raises:
        ValueError: The header lacks a required column.
    """
    with source_path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, restval="")
        missing_columns = [
            column for column in columns.model_dump().values() if column not in (reader.fieldnames or ())
        ]
        if missing_columns:
            raise ValueError(f"missing columns {', '.join(missing_columns)} in {source_path}")
        yield from reader


def _sha256_file(file_path: Path) -> str:
    """Returns the lowercase hexadecimal SHA-256 digest of `file_path`."""
    with file_path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _write_question_table(table_path: Path, groups: Iterable[QuestionGroup], columns: TableColumns) -> None:
    """Writes the translator table CSV with a UTF-8 BOM and an empty translation column."""
    # The BOM makes Excel read Vietnamese correctly once translators fill the file in.
    with table_path.open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns.model_dump().values())
        for group in groups:
            writer.writerow(
                (
                    group.question,
                    group.question_category,
                    group.train_pair_count,
                    group.unique_answer_count,
                    "",
                )
            )
