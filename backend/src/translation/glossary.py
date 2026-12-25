"""Checks the locked glossary before translating English QA pairs."""

import csv
import re
import unicodedata
from collections.abc import Iterable, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class GlossarySettings(BaseModel):
    """Versioned CSV of canonical crop and disease names."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    path: Path
    version: str = Field(min_length=1)

    def load(self, labels: Iterable[tuple[str, str]]) -> dict[tuple[str, str], tuple[str, str]]:
        """Read the glossary once before translation and check the required labels."""
        glossary = {}
        with self.path.open(encoding="utf-8-sig", newline="") as source:
            rows = csv.reader(source, strict=True)
            if next(rows, None) != ["crop", "disease", "crop_vi", "disease_vi"]:
                raise ValueError(f"Expected crop,disease,crop_vi,disease_vi in {self.path}")
            for row in rows:
                if len(row) != 4 or not row[0].strip() or not row[1].strip():
                    raise ValueError(f"Invalid glossary row at {self.path}:{rows.line_num}")
                crop, disease, crop_vi, disease_vi = (value.strip() for value in row)
                key = (crop, disease)
                if key in glossary:
                    raise ValueError(f"Duplicate glossary entry for {crop} / {disease} at {self.path}:{rows.line_num}")
                glossary[key] = (crop_vi, disease_vi)
        require_glossary_coverage(labels, glossary)
        return glossary


def require_glossary_coverage(
    labels: Iterable[tuple[str, str]],
    glossary: Mapping[tuple[str, str], tuple[str, str]],
) -> None:
    """Require Vietnamese names for each distinct crop and disease combination.

    Args:
        labels: Canonical (crop, disease) pairs from the English dataset.
        glossary: Canonical pairs mapped to Vietnamese (crop, disease) names.

    Raises:
        ValueError: If any required entry is missing or either name is blank.
    """
    missing = []
    for crop, disease in sorted(set(labels)):
        names = glossary.get((crop, disease))
        if not names or not all(name.strip() for name in names):
            missing.append(f"{crop} / {disease}")
    if missing:
        raise ValueError(f"Missing Vietnamese names for: {', '.join(missing)}")


def mentions_term(text: str, term: str) -> bool:
    """Match a complete glossary phrase, including names with punctuation."""
    normalized = " ".join(unicodedata.normalize("NFC", text).casefold().split())
    phrase = " ".join(unicodedata.normalize("NFC", term).casefold().split())
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", normalized) is not None
