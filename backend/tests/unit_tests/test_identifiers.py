"""Unit tests for the shared UUIDv7 generator and the review display ID."""

import time
import uuid
from uuid import UUID

from src.identifiers import generate_uuid7
from src.reviews.schema import ReviewEvidence, ReviewItem
from src.validation.schema import PairVerdict, VerdictRoute, VerdictStatus


def _minimal_verdict() -> PairVerdict:
    return PairVerdict(
        pair_id="pair_p0",
        image_id="img_p0",
        image_reference="img_p0.png",
        group_id="grp_p0",
        split="validation",
        question_type="diagnosis",
        question_english="What disease?",
        answer_english="Red leaf spot",
        labels={"crop": "tea", "disease": "red leaf spot", "category": "disease", "severity": "mild"},
        question_vietnamese="Bệnh gì?",
        answer_vietnamese="Đốm lá đỏ",
        run_id="run1",
        batch_id="batch1",
        attempt=1,
        policy_version="v1",
        rule_flags=[],
        judges_skipped=False,
        judge_votes=[],
        route=VerdictRoute.HUMAN,
        status=VerdictStatus.PENDING,
    )


def _minimal_review(**overrides) -> ReviewItem:
    data = {
        "run_id": "run1",
        "target_ids": ["pair_p0"],
        "priority": "P2",
        "evidence": ReviewEvidence(pair=_minimal_verdict()),
    }
    data.update(overrides)
    return ReviewItem(**data)


def test_generate_uuid7_returns_rfc_9562_version_7() -> None:
    value = generate_uuid7()
    assert isinstance(value, UUID)
    assert value.version == 7
    assert value.variant == uuid.RFC_4122


def test_generate_uuid7_is_unique_in_a_tight_loop() -> None:
    values = {generate_uuid7() for _ in range(10_000)}
    assert len(values) == 10_000


def test_generate_uuid7_sorts_by_creation_time_across_milliseconds() -> None:
    first = generate_uuid7()
    while (time.time_ns() // 1_000_000) == (first.int >> 80):
        time.sleep(0.001)
    second = generate_uuid7()
    assert str(first) < str(second)


def test_review_item_default_review_id_is_uuid7() -> None:
    item = _minimal_review()
    assert item.review_id.version == 7


def test_display_id_formats_seq_with_four_digits() -> None:
    assert _minimal_review(seq=7).display_id == "REV-0007"


def test_display_id_handles_five_digits() -> None:
    assert _minimal_review(seq=12345).display_id == "REV-12345"


def test_display_id_is_none_without_seq() -> None:
    assert _minimal_review().display_id is None


def test_seq_is_excluded_from_model_dump() -> None:
    dumped = _minimal_review(seq=7).model_dump(mode="json")
    assert "seq" not in dumped
    assert dumped["display_id"] == "REV-0007"
