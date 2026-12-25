"""Deterministic checks (5.1) of one English text against its Vietnamese translation.

A flag is a hint for `decide()`, not a verdict. Full label equivalence and answer type remain unchecked.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from src.translation.glossary import mentions_term, term_spans


class TranslationRuleSettings(BaseModel):
    """The `translation_rules` section of the pipeline config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The pattern rejects phrases and capitals, which would never match a lowercased word.
    english_words: frozenset[Annotated[str, StringConstraints(pattern=r"^[a-z]+$")]]


class TranslationRule(StrEnum):
    ADDED_LABEL = "added_label"
    NUMBER_MISMATCH = "number_mismatch"
    LEFTOVER_ENGLISH = "leftover_english"


@dataclass(frozen=True, slots=True)
class RuleFlag:
    """One rule that a translation triggered, with what triggered it.

    `details` holds entries such as "missing 2.5" and "extra 3" for a number mismatch, and the lowercased words for
    leftover English.
    """

    rule: TranslationRule
    details: tuple[str, ...]


def check_translation(
    english_text: str,
    vietnamese_text: str,
    settings: TranslationRuleSettings,
    *,
    glossary: Mapping[str, str] | None = None,
) -> list[RuleFlag]:
    """Check one field against its source and optional English-to-Vietnamese label map."""
    details_by_rule = {
        TranslationRule.NUMBER_MISMATCH: _find_number_differences(english_text, vietnamese_text),
        TranslationRule.LEFTOVER_ENGLISH: _find_english_words(vietnamese_text, settings.english_words),
    }
    if glossary:
        details_by_rule[TranslationRule.ADDED_LABEL] = _added_terms(english_text, vietnamese_text, glossary)
    return [RuleFlag(rule, details) for rule, details in details_by_rule.items() if details]


def _added_terms(english: str, vietnamese: str, glossary: Mapping[str, str]) -> tuple[str, ...]:
    """Ignore shorter matches only where a translated source phrase covers them."""
    expected = {target for source, target in glossary.items() if mentions_term(english, source)}
    covered = [span for target in expected for span in term_spans(vietnamese, target)]
    added = []
    for target in dict.fromkeys(glossary.values()):
        if target in expected:
            continue
        for start, end in term_spans(vietnamese, target):
            if not any(left <= start and end <= right for left, right in covered):
                added.append(target)
                break
    return tuple(added)


def _find_number_differences(english_text: str, vietnamese_text: str) -> tuple[str, ...]:
    """Lists the numbers missing from the translation, then the extra ones, written with a decimal point.

    Order, signs and units are ignored: "1-2" is the numbers 1 and 2, and "30%" is 30. Only digits are read, so
    "two weeks" translated as "2 tuần" is a known false alarm.
    """
    english_numbers = _read_numbers(english_text, thousands_separator=",")
    # Translators may keep the English format, so "1.500" can be 1500 or 1.5. The closer reading counts, which means
    # that 1.5 mistranslated as "1.500" goes unnoticed.
    differences = []
    for thousands_separator in (".", ","):
        vietnamese_numbers = _read_numbers(vietnamese_text, thousands_separator)
        missing = [f"missing {number}" for number in (english_numbers - vietnamese_numbers).elements()]
        extra = [f"extra {number}" for number in (vietnamese_numbers - english_numbers).elements()]
        differences.append((*missing, *extra))
    return min(differences, key=len)


def _read_numbers(text: str, thousands_separator: str) -> Counter[Decimal]:
    """Counts the numbers in `text`; `thousands_separator` settles forms such as "1.500" that have two readings."""
    return Counter(
        _parse_number(number_text, thousands_separator) for number_text in re.findall(r"\d+(?:[.,]\d+)*", text)
    )


def _parse_number(number_text: str, thousands_separator: str) -> Decimal:
    separators = re.findall(r"[.,]", number_text)
    # A repeated separator, as in "1.500.000", can only group digits. A single one groups when three digits follow it.
    is_grouped = len(set(separators)) == 1 and (
        len(separators) > 1
        or (separators[0] == thousands_separator and re.fullmatch(r"[1-9]\d{0,2}[.,]\d{3}", number_text))
    )
    if is_grouped:
        return Decimal(re.sub(r"[.,]", "", number_text))
    # Any separator before the last one groups digits; the last one is the decimal mark.
    return Decimal(number_text.replace(",", ".").replace(".", "", len(separators) - 1))


def _find_english_words(vietnamese_text: str, english_words: frozenset[str]) -> tuple[str, ...]:
    """Lists each English word left in the translation once, in order of appearance."""
    # In decomposed text, "thể" is "the" plus combining marks and would read as the English word.
    composed_text = unicodedata.normalize("NFC", vietnamese_text).lower()
    words = re.findall(r"[^\W\d_]+", composed_text)
    return tuple(dict.fromkeys(word for word in words if word in english_words))
