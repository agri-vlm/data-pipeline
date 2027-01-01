"""Deterministic checks (5.1) of translated QA pairs against their English sources.

A flag is a hint for `decide()`, not a verdict.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from src.translation.glossary import mentions_term, term_spans
from src.translation.schema import TranslatedPair

_AFFIRMATIVE_MARKERS = ("có", "đúng", "vâng", "phải")
_NEGATIVE_MARKERS = ("không", "chưa", "sai")


class TranslationRuleSettings(BaseModel):
    """The `translation_rules` section of the pipeline config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The pattern rejects phrases and capitals, which would never match a lowercased word.
    english_words: frozenset[Annotated[str, StringConstraints(pattern=r"^[a-z]+$")]]
    min_english_words: int = Field(default=1, ge=1)
    diagnosis_question_types: frozenset[str] = Field(
        default_factory=lambda: frozenset({"diagnosis", "specific disease identification"})
    )


class RuleSeverity(StrEnum):
    BLOCKING = "blocking"
    WARNING = "warning"


class RuleField(StrEnum):
    INPUT = "input"
    QUESTION = "question"
    ANSWER = "answer"
    PAIR = "pair"


class TranslationRule(StrEnum):
    INPUT = "input"
    MISSING_LABEL = "missing_label"
    ADDED_LABEL = "added_label"
    NUMBER_MISMATCH = "number_mismatch"
    ANSWER_TYPE = "answer_type"
    LEFTOVER_ENGLISH = "leftover_english"
    ANSWER_LEAK = "answer_leak"


@dataclass(frozen=True, slots=True)
class RuleFlag:
    """One rule that a translation triggered, with what triggered it.

    `details` holds entries such as "missing 2.5" and "extra 3" for a number mismatch, and the lowercased words for
    leftover English.
    """

    rule: TranslationRule
    details: tuple[str, ...]
    severity: RuleSeverity = RuleSeverity.BLOCKING
    field: RuleField = RuleField.PAIR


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
    return [
        RuleFlag(
            rule,
            details,
            severity=RuleSeverity.WARNING if rule is TranslationRule.ADDED_LABEL else RuleSeverity.BLOCKING,
        )
        for rule, details in details_by_rule.items()
        if details
    ]


def check_pair(
    pair: TranslatedPair,
    settings: TranslationRuleSettings,
    glossary: Mapping[str, str] | None = None,
    *,
    images_root: Path | None = None,
) -> list[RuleFlag]:
    """Check one translated pair across input, numbers, language, labels, answer type and leaks."""
    flags: list[RuleFlag] = []
    if input_details := _check_input(pair, images_root):
        flags.append(RuleFlag(TranslationRule.INPUT, input_details, RuleSeverity.BLOCKING, RuleField.INPUT))

    fields = (
        (RuleField.QUESTION, pair.question_english, pair.question_vietnamese),
        (RuleField.ANSWER, pair.answer_english, pair.answer_vietnamese),
    )
    for field, english, vietnamese in fields:
        if number_details := _find_number_differences(english, vietnamese):
            flags.append(RuleFlag(TranslationRule.NUMBER_MISMATCH, number_details, RuleSeverity.BLOCKING, field))
        english_found = _find_english_words(vietnamese, settings.english_words)
        if len(english_found) >= settings.min_english_words:
            flags.append(RuleFlag(TranslationRule.LEFTOVER_ENGLISH, english_found, RuleSeverity.BLOCKING, field))
        if glossary:
            if missing := _missing_terms(english, vietnamese, glossary):
                flags.append(RuleFlag(TranslationRule.MISSING_LABEL, missing, RuleSeverity.BLOCKING, field))
            if added := _added_terms(english, vietnamese, glossary):
                flags.append(RuleFlag(TranslationRule.ADDED_LABEL, added, RuleSeverity.WARNING, field))

    if answer_details := _check_answer_type(pair):
        flags.append(RuleFlag(TranslationRule.ANSWER_TYPE, answer_details, RuleSeverity.BLOCKING, RuleField.ANSWER))
    if leak_details := _check_answer_leak(pair, settings, glossary):
        flags.append(RuleFlag(TranslationRule.ANSWER_LEAK, leak_details, RuleSeverity.BLOCKING, RuleField.QUESTION))
    return flags


def _check_input(pair: TranslatedPair, images_root: Path | None) -> tuple[str, ...]:
    text_fields = (
        ("question_english", pair.question_english),
        ("answer_english", pair.answer_english),
        ("question_vietnamese", pair.question_vietnamese),
        ("answer_vietnamese", pair.answer_vietnamese),
    )
    details = [f"empty {name}" for name, value in text_fields if not value.strip()]
    if images_root is None:
        return tuple(details)
    candidate = resolve_image_path(images_root, pair.image_reference, pair.image_id)
    if candidate is None:
        details.append(f"missing image {pair.image_reference}")
    elif image_media_type(candidate) is None:
        details.append(f"unreadable image {pair.image_reference}")
    return tuple(details)


def resolve_image_path(images_root: Path, image_reference: str, image_id: str) -> Path | None:
    root = images_root.resolve()
    for relative_name in (image_reference, image_id):
        candidate = (root / relative_name).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return candidate
    return None


def find_image(images_root: Path, image_reference: str, image_id: str) -> tuple[Path, str] | None:
    """Find a readable image file and its media type, or None when unavailable."""
    path = resolve_image_path(images_root, image_reference, image_id)
    if path and (media_type := image_media_type(path)):
        return path, media_type
    return None


def image_media_type(path: Path) -> str | None:
    try:
        with path.open("rb") as image:
            header = image.read(12)
    except OSError:
        return None
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    return None


def _missing_terms(english: str, vietnamese: str, glossary: Mapping[str, str]) -> tuple[str, ...]:
    """Ignore shorter source matches covered by a longer glossary phrase in the English text."""
    matched_spans = [
        (start, end, target) for source, target in glossary.items() for start, end in term_spans(english, source)
    ]
    expected: dict[str, None] = {}
    for start, end, target in matched_spans:
        is_covered = any(
            other_start <= start and end <= other_end and (other_start, other_end) != (start, end)
            for other_start, other_end, _ in matched_spans
        )
        if not is_covered:
            expected[target] = None
    return tuple(target for target in expected if not mentions_term(vietnamese, target))


def _check_answer_type(pair: TranslatedPair) -> tuple[str, ...]:
    english_norm = re.sub(r"[\s.!?,;:]+$", "", pair.answer_english.strip().casefold())
    vietnamese_stripped = pair.answer_vietnamese.strip()
    if not vietnamese_stripped:
        return ()

    binary_match = re.match(r"^(yes|no)(?:$|[,;:—–-])", english_norm)
    is_numeric_closed = pair.answer_type == "closed" and bool(re.fullmatch(r"\d+(?:[.,]\d+)*", english_norm))
    if binary_match is None and not is_numeric_closed:
        return ()
    if vietnamese_stripped.endswith("?"):
        return ("answer became a question",)
    if binary_match is None:
        return ()

    first_clause = re.split(r"[,.;:!?—–-]", vietnamese_stripped, maxsplit=1)[0]
    if binary_match.group(1) == "yes":
        if not any(mentions_term(first_clause, marker) for marker in _AFFIRMATIVE_MARKERS):
            return ("expected affirmative answer",)
    elif not any(mentions_term(first_clause, marker) for marker in _NEGATIVE_MARKERS):
        return ("expected negative answer",)
    return ()


def _check_answer_leak(
    pair: TranslatedPair, settings: TranslationRuleSettings, glossary: Mapping[str, str] | None
) -> tuple[str, ...]:
    diagnosis_types = {question_type.strip().casefold() for question_type in settings.diagnosis_question_types}
    if pair.question_type.strip().casefold() not in diagnosis_types:
        return ()
    disease = pair.labels.disease.strip()
    if not disease or mentions_term(pair.question_english, disease):
        return ()
    candidates = [
        target for source, target in (glossary or {}).items() if _normalize_key(source) == _normalize_key(disease)
    ]
    candidates.append(disease)
    return tuple(dict.fromkeys(term for term in candidates if mentions_term(pair.question_vietnamese, term)))


def _normalize_key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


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
