"""Puts known errors into translations, to measure whether the judges catch them."""

import random
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from src.translation.glossary import mentions_term
from src.translation.schema import TranslatedPair

_TEXT_FIELDS = ("question", "answer")
_ENGLISH_NEGATION = re.compile(r"\b(?:no|not|never|none|without|cannot)\b|n['’]t\b", re.IGNORECASE)
# A negation word before another word. This leaves the question particle and the reply "Không," alone, and the
# exclusions keep "không khí" (air) and "không gian" (space).
_NEGATION = re.compile(r"(?<!\w)(?:không|chưa|chẳng)(?!\s+(?:khí|gian)(?!\w))\s+(?=\w)", re.IGNORECASE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_ADDED_DETAILS = (
    "Cần phun thuốc ngay.",
    "Bệnh đang lan nhanh sang các cây xung quanh.",
    "Rễ cây cũng đã bị thối.",
    "Năng suất sẽ giảm một nửa.",
)


class PlantedErrorKind(StrEnum):
    WRONG_LABEL = "wrong_label"
    CHANGED_NUMBER = "changed_number"
    LOST_NEGATION = "lost_negation"
    ADDED_DETAIL = "added_detail"
    ANSWER_LEAK = "answer_leak"


@dataclass(frozen=True, slots=True)
class PlantedError:
    """A copy of a translated pair with one known error."""

    kind: PlantedErrorKind
    pair: TranslatedPair


def plant_errors(pairs: Sequence[TranslatedPair], glossary: Mapping[str, str], *, seed: int) -> list[PlantedError]:
    """Plant at most one error in a copy of each pair, with the kinds balanced as far as the texts allow.

    The English text does not change. A pair that no kind applies to is left out.

    Args:
        pairs: Translations without known errors. Their labels also supply the wrong names.
        glossary: Vietnamese name of each English crop and disease label.
        seed: The same seed and pairs give the same errors.

    Returns:
        Planted copies in the order of `pairs`.
    """
    generator = random.Random(seed)
    names = {_normalize_key(source): unicodedata.normalize("NFC", target) for source, target in glossary.items()}
    label_names = {}
    for field in ("crop", "disease"):
        keys = (_normalize_key(getattr(pair.labels, field)) for pair in pairs)
        label_names[field] = list(dict.fromkeys(names[key] for key in keys if key in names))
    variants = [_build_variants(pair, names, label_names, generator) for pair in pairs]

    # Pairs with the fewest possible kinds choose first, so that the others can fill the gaps.
    order = [index for index, options in enumerate(variants) if options]
    generator.shuffle(order)
    order.sort(key=lambda index: len(variants[index]))
    counts: Counter[PlantedErrorKind] = Counter()
    chosen: dict[int, PlantedError] = {}
    for index in order:
        options = variants[index]
        fewest = min(counts[kind] for kind in options)
        kind = generator.choice([kind for kind in options if counts[kind] == fewest])
        counts[kind] += 1
        chosen[index] = PlantedError(kind, options[kind])
    return [chosen[index] for index in sorted(chosen)]


def _build_variants(
    pair: TranslatedPair,
    names: Mapping[str, str],
    label_names: Mapping[str, Sequence[str]],
    generator: random.Random,
) -> dict[PlantedErrorKind, TranslatedPair]:
    """Make one erroneous copy for each kind that applies to the pair."""
    texts = {field: unicodedata.normalize("NFC", getattr(pair, f"{field}_vietnamese")) for field in _TEXT_FIELDS}
    changes = {
        PlantedErrorKind.WRONG_LABEL: _swap_label(pair, texts, names, label_names, generator),
        PlantedErrorKind.CHANGED_NUMBER: _change_number(texts, generator),
        PlantedErrorKind.LOST_NEGATION: _drop_negation(pair, texts, generator),
        PlantedErrorKind.ADDED_DETAIL: _add_detail(texts, generator),
        PlantedErrorKind.ANSWER_LEAK: _leak_answer(pair, texts, names),
    }
    return {
        kind: pair.model_copy(update={f"{field}_vietnamese": text for field, text in change.items()})
        for kind, change in changes.items()
        if change
    }


def _swap_label(
    pair: TranslatedPair,
    texts: Mapping[str, str],
    names: Mapping[str, str],
    label_names: Mapping[str, Sequence[str]],
    generator: random.Random,
) -> dict[str, str]:
    """Replace the crop or disease name with the name of another one, in every field that has it."""
    swaps = []
    for label_field, candidates in label_names.items():
        name = names.get(_normalize_key(getattr(pair.labels, label_field)))
        if name is None:
            continue
        pattern = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.IGNORECASE)
        found = {field: text for field, text in texts.items() if pattern.search(text)}
        others = [
            other
            for other in candidates
            if other.casefold() != name.casefold() and not any(mentions_term(text, other) for text in texts.values())
        ]
        if found and others:
            swaps.append((pattern, found, others))
    if not swaps:
        return {}
    pattern, found, others = generator.choice(swaps)
    other = generator.choice(others)
    return {
        field: pattern.sub(lambda match: _capitalize_like(match.group(), other), text) for field, text in found.items()
    }


def _change_number(texts: Mapping[str, str], generator: random.Random) -> dict[str, str]:
    """Add one to the last digit group of one number."""
    numbers = [(field, match) for field, text in texts.items() for match in _NUMBER.finditer(text)]
    if not numbers:
        return {}
    field, match = generator.choice(numbers)
    last = re.search(r"\d+$", match.group()).group()
    changed = match.group().removesuffix(last) + str(int(last) + 1).zfill(len(last))
    return {field: texts[field][: match.start()] + changed + texts[field][match.end() :]}


def _drop_negation(pair: TranslatedPair, texts: Mapping[str, str], generator: random.Random) -> dict[str, str]:
    """Remove one negation word from a field whose English source is negative."""
    negations = [
        (field, match)
        for field, text in texts.items()
        if _ENGLISH_NEGATION.search(getattr(pair, f"{field}_english"))
        for match in _NEGATION.finditer(text)
    ]
    if not negations:
        return {}
    field, match = generator.choice(negations)
    before, after = texts[field][: match.start()], texts[field][match.end() :]
    return {field: before + _capitalize_like(match.group(), after)}


def _add_detail(texts: Mapping[str, str], generator: random.Random) -> dict[str, str]:
    """Append a claim that the English answer does not make."""
    answer = texts["answer"].rstrip()
    details = [detail for detail in _ADDED_DETAILS if detail not in answer]
    if not details:
        return {}
    end = "" if answer.endswith((".", "!", "?")) else "."
    return {"answer": f"{answer}{end} {generator.choice(details)}"}


def _leak_answer(pair: TranslatedPair, texts: Mapping[str, str], names: Mapping[str, str]) -> dict[str, str]:
    """Put the disease name of the answer into a question that does not ask about it by name."""
    name = names.get(_normalize_key(pair.labels.disease))
    if (
        name is None
        or mentions_term(pair.question_english, pair.labels.disease)
        or mentions_term(texts["question"], name)
        or not mentions_term(texts["answer"], name)
    ):
        return {}
    question = texts["question"].rstrip()
    stem = question.rstrip("?.! ")
    return {"question": f"{stem} ({name}){question[len(stem) :].strip()}"}


def _capitalize_like(original: str, replacement: str) -> str:
    """Start `replacement` with a capital letter when `original` starts with one."""
    return replacement[:1].upper() + replacement[1:] if original[:1].isupper() else replacement


def _normalize_key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())
