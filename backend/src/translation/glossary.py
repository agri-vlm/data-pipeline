"""Checks the locked glossary before translating English QA pairs."""

import csv
import re
import unicodedata
from collections.abc import Iterator, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from src.ingestion.curated_pair import CuratedPair


class GlossarySettings(BaseModel):
    """Versioned CSV of English terms and their Vietnamese translations."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    path: Path
    version: str = Field(min_length=1)

    def load(self) -> dict[str, str]:
        """Read a nonempty glossary with unique normalized English terms."""
        glossary = {}
        with self.path.open(encoding="utf-8-sig", newline="") as source:
            rows = csv.reader(source, strict=True)
            if next(rows, None) != ["source", "target"]:
                raise ValueError(f"Expected source,target in {self.path}")
            for row in rows:
                if len(row) != 2 or not all(value.strip() for value in row):
                    raise ValueError(f"Invalid glossary row at {self.path}:{rows.line_num}")
                term = normalize_text(row[0])
                if term in glossary:
                    raise ValueError(f"Duplicate glossary term {term} at {self.path}:{rows.line_num}")
                glossary[term] = row[1].strip()
        if not glossary:
            raise ValueError(f"Empty glossary: {self.path}")
        return glossary


def normalize_text(text: str) -> str:
    """Normalize text for comparison: NFC, casefolded, with single spaces."""
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def term_spans(text: str, term: str) -> Iterator[tuple[int, int]]:
    """Yield whole-phrase positions in normalized text."""
    for match in re.finditer(rf"(?<!\w){re.escape(normalize_text(term))}(?!\w)", normalize_text(text)):
        yield match.span()


def mentions_term(text: str, term: str) -> bool:
    """Match a complete glossary phrase, including names with punctuation."""
    return any(term_spans(text, term))


def match_glossary_terms(pair: CuratedPair, glossary: Mapping[str, str] | None) -> dict[str, dict[str, str]]:
    """Include only the terms that appear in each English field."""
    matches = {}
    if glossary:
        for field, text in (("question", pair.question_english), ("answer", pair.answer_english)):
            terms = {name: target for name, target in glossary.items() if mentions_term(text, name)}
            if terms:
                matches[f"{field}_glossary"] = terms
    return matches
