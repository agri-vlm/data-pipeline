"""Integration tests for the blind audit (Step 1) against an isolated PostgreSQL schema."""

import base64
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg_pool import ConnectionPool

from src.app_config import PipelineConfig
from src.audits.schema import (
    AuditAssignment,
    AuditGrade,
    AuditGroupSettings,
    AuditItem,
    AuditItemView,
    AuditPair,
    AuditProgress,
    AuditSettings,
    OpenAudit,
)
from src.audits.service import AuditService
from src.audits.store import AuditRepository
from src.reviews.service import ReviewService
from src.reviews.store import ReviewRepository
from src.runs.checkpoints import Checkpoints
from src.runs.store import RunConflict
from src.statistics import calculate_hypergeometric_bound
from src.validation.schema import BatchGateReport

BATCH_ID = "batch-1"
MODE = "dry_run"


@pytest.fixture
def audit_env(review_database, tmp_path):
    """Wire an AuditService to the isolated review database, with a service factory per settings."""
    with ConnectionPool(review_database) as pool:
        review_repository = ReviewRepository(pool)
        review_repository.initialize()
        audit_repository = AuditRepository(pool)

        def make_service(settings: AuditSettings | None, images_root=None, repository=None) -> AuditService:
            reviews = ReviewService(PipelineConfig(), review_repository, Checkpoints(tmp_path / "checkpoints"))
            return AuditService(repository or audit_repository, reviews, settings, images_root)

        yield SimpleNamespace(pool=pool, audits=audit_repository, make_service=make_service)


def make_settings(**overrides) -> AuditSettings:
    options = {
        "confidence": 0.95,
        "group_1": AuditGroupSettings(ceiling=0.03, sample_size=4),
        "group_2": AuditGroupSettings(ceiling=0.05, sample_size=4),
        "double_graded_share": 0.0,
        "max_samples": 2,
    }
    options.update(overrides)
    return AuditSettings(**options)


def make_pair(pair_id: str, group: int = 1, accepted: bool = False) -> AuditPair:
    return AuditPair(
        pair_id=pair_id,
        group=group,
        accepted=accepted,
        question_english=f"Question {pair_id}?",
        answer_english=f"Answer {pair_id}.",
        question_vietnamese=f"Câu hỏi {pair_id}?",
        answer_vietnamese=f"Câu trả lời {pair_id}.",
        image_id=f"image-{pair_id}",
        image_reference=f"image-{pair_id}.png",
    )


def add_review_decision(pool, pair_id: str, reviewer: str, run_id: str = "review-run") -> None:
    """Save a review decision on a pair in another run, directly in the review queue."""
    with pool.connection() as connection:
        connection.execute(
            """
            INSERT INTO review_queue
                (review_id, run_id, attempt, kind, target_ids, priority, created_at,
                 label, reviewer, labeled_at, evidence)
            VALUES (%s, %s, 1, 'qa_validation', %s, 'P2', now(), 'accepted', %s, now(), '{}'::jsonb)
            """,
            (uuid4(), run_id, [pair_id], reviewer),
        )


def grade_open_items(service: AuditService, repository: AuditRepository, run_id: str, errors_by_pair=None) -> None:
    """Grade every open item of a run, with one unique grader per item."""
    errors_by_pair = errors_by_pair or {}
    for item in repository.list_items(run_id):
        if item.grader_key is None:
            service.save_grade(
                item.item_id,
                AuditGrade(
                    grader=f"grader-{item.item_id}", has_error=errors_by_pair.get(item.pair_id, False), note=None
                ),
            )


def pair_ids_by_item(repository: AuditRepository, run_id: str) -> dict:
    return {item.item_id: item.pair_id for item in repository.list_items(run_id)}


def test_drawing_samples_each_group_without_duplicates(audit_env):
    service = audit_env.make_service(make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=3)))
    pairs = [make_pair(f"g1-{index}") for index in range(5)] + [make_pair(f"g2-{index}", group=2) for index in range(2)]

    service.evaluate("run-draw", BATCH_ID, MODE, pairs)

    sample = audit_env.audits.get_sample("run-draw")
    assert sample is not None
    # group_N_size is the group population; the drawn sizes show in the items below.
    assert sample.group_1_size == 5
    assert sample.group_2_size == 2
    items = audit_env.audits.list_items("run-draw")
    assert len(items) == 5
    for group, size in ((1, 3), (2, 2)):
        pair_ids = [item.pair_id for item in items if item.group == group]
        assert len(pair_ids) == size
        assert len(set(pair_ids)) == size
    assert all(item.item_id.version == 4 for item in items)


def test_double_grades_go_only_to_eligible_pairs(audit_env):
    """Accepted pairs and pairs reviewed in any run never get a second grade."""
    service = audit_env.make_service(
        make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=10), double_graded_share=0.5)
    )
    pairs = [make_pair(f"pair-{index}", accepted=index < 4) for index in range(10)]
    accepted = {pair.pair_id for pair in pairs if pair.accepted}
    reviewed = {f"pair-{index}" for index in range(4, 7)}
    for pair_id in reviewed:
        add_review_decision(audit_env.pool, pair_id, reviewer="someone")
    # 3 eligible pairs remain. ceil(0.5 * 10) = 5 requested, so all 3 eligible pairs get two items.

    service.evaluate("run-double", BATCH_ID, MODE, pairs)

    counts = Counter(item.pair_id for item in audit_env.audits.list_items("run-double"))
    assert sum(counts.values()) == 13
    assert {pair_id for pair_id, count in counts.items() if count == 2} == set(counts) - accepted - reviewed
    assert all(counts[pair_id] == 1 for pair_id in accepted | reviewed)


def test_assign_skips_pairs_the_grader_reviewed_in_any_run(audit_env):
    service = audit_env.make_service(make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=3)))
    pairs = [make_pair("pair-a"), make_pair("pair-b"), make_pair("pair-c")]
    service.evaluate("run-assign", BATCH_ID, MODE, pairs)
    add_review_decision(audit_env.pool, "pair-a", reviewer="Alice", run_id="other-run-1")
    # The NFD form of the same name that the next grader uses in NFC.
    add_review_decision(audit_env.pool, "pair-b", reviewer="A\u0301nh", run_id="other-run-2")
    by_item = pair_ids_by_item(audit_env.audits, "run-assign")

    alice = service.assign("run-assign", "  ALICE ")
    assert alice.item is not None
    assert by_item[alice.item.item_id] in {"pair-b", "pair-c"}
    assert alice.waiting_for_others is None
    assert alice.progress == AuditProgress(graded=0, total=3)

    anh = service.assign("run-assign", "Ánh")
    assert anh.item is not None
    assert by_item[anh.item.item_id] in {"pair-a", "pair-c"}
    assert anh.waiting_for_others is None

    # Grade every item Alice can take: no item is left, and the count names the one she cannot take.
    for item in audit_env.audits.list_items("run-assign"):
        if item.pair_id != "pair-a":
            service.save_grade(item.item_id, AuditGrade(grader="alice", has_error=False, note=None))
    done = service.assign("run-assign", "alice")
    assert done.item is None
    assert done.waiting_for_others == 1


def test_waiting_for_others_is_null_beside_an_item_and_a_number_without_one(audit_env):
    """The count is null while an item is offered, for single and double pairs, before and after grades."""
    service = audit_env.make_service(
        make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2), double_graded_share=0.5)
    )
    service.evaluate("run-waiting", BATCH_ID, MODE, [make_pair("pair-s"), make_pair("pair-d")])
    items = audit_env.audits.list_items("run-waiting")
    assert len(items) == 3
    counts = Counter(item.pair_id for item in items)
    double_pair = next(pair_id for pair_id, count in counts.items() if count == 2)
    single_item = next(item for item in items if item.pair_id != double_pair)
    double_items = [item for item in items if item.pair_id == double_pair]
    by_item = pair_ids_by_item(audit_env.audits, "run-waiting")

    # A double-graded pair on offer before any grade: the count is null.
    offered = service.assign("run-waiting", "alice", skip=[single_item.item_id])
    assert offered.item is not None
    assert by_item[offered.item.item_id] == double_pair
    assert offered.waiting_for_others is None

    # A single-graded pair on offer before any grade: the count is null.
    offered = service.assign("run-waiting", "alice", skip=[double_items[0].item_id])
    assert offered.item is not None
    assert offered.item.item_id == single_item.item_id
    assert offered.waiting_for_others is None

    # After a grade, a single-graded pair on offer: still null.
    service.save_grade(double_items[0].item_id, AuditGrade(grader="alice", has_error=False, note=None))
    offered = service.assign("run-waiting", "alice")
    assert offered.item is not None
    assert offered.item.item_id == single_item.item_id
    assert offered.waiting_for_others is None
    service.save_grade(single_item.item_id, AuditGrade(grader="alice", has_error=False, note=None))

    # After grades, a double-graded pair on offer to another grader: still null.
    offered = service.assign("run-waiting", "bob")
    assert offered.item is not None
    assert by_item[offered.item.item_id] == double_pair
    assert offered.waiting_for_others is None

    # Only without an item does the count appear: Alice cannot take the open item of her graded pair.
    done = service.assign("run-waiting", "alice")
    assert done.item is None
    assert done.waiting_for_others == 1


def test_assign_and_save_grade_reject_unknown_ids(audit_env):
    service = audit_env.make_service(make_settings())

    with pytest.raises(KeyError):
        service.assign("unknown-run", "alice")
    with pytest.raises(KeyError):
        service.save_grade(uuid4(), AuditGrade(grader="alice", has_error=False, note=None))
    with pytest.raises(KeyError):
        service.get_image(uuid4())


def test_save_grade_accepts_an_identical_resend(audit_env):
    service = audit_env.make_service(make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2)))
    service.evaluate("run-resend", BATCH_ID, MODE, [make_pair("pair-a"), make_pair("pair-b")])
    item = audit_env.audits.list_items("run-resend")[0]
    grade = AuditGrade(grader="alice", has_error=True, note="Wrong disease")

    first = service.save_grade(item.item_id, grade)
    second = service.save_grade(item.item_id, grade)

    assert first == AuditProgress(graded=1, total=2)
    assert second == first


@pytest.mark.parametrize(
    "grade",
    [
        AuditGrade(grader=" ALICE ", has_error=False, note="Wrong disease"),
        AuditGrade(grader="alice", has_error=True, note="Another note"),
        AuditGrade(grader="bob", has_error=True, note="Wrong disease"),
    ],
)
def test_save_grade_rejects_a_different_second_grade(audit_env, grade):
    service = audit_env.make_service(make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2)))
    service.evaluate("run-resend", BATCH_ID, MODE, [make_pair("pair-a"), make_pair("pair-b")])
    item = audit_env.audits.list_items("run-resend")[0]
    service.save_grade(item.item_id, AuditGrade(grader="alice", has_error=True, note="Wrong disease"))

    with pytest.raises(RunConflict):
        service.save_grade(item.item_id, grade)


def test_save_grade_rejects_a_pair_the_grader_reviewed_in_any_run(audit_env):
    service = audit_env.make_service(make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2)))
    service.evaluate("run-reviewed", BATCH_ID, MODE, [make_pair("pair-a"), make_pair("pair-b")])
    add_review_decision(audit_env.pool, "pair-a", reviewer="Alice", run_id="other-run")
    item = next(item for item in audit_env.audits.list_items("run-reviewed") if item.pair_id == "pair-a")

    with pytest.raises(RunConflict):
        service.save_grade(item.item_id, AuditGrade(grader=" ALICE ", has_error=False, note=None))


def test_one_grader_cannot_grade_both_items_of_a_pair(audit_env):
    service = audit_env.make_service(
        make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2), double_graded_share=1.0)
    )
    service.evaluate("run-pair", BATCH_ID, MODE, [make_pair("pair-a"), make_pair("pair-b")])
    items = audit_env.audits.list_items("run-pair")
    assert len(items) == 4
    first, second = [item for item in items if item.pair_id == "pair-a"]

    service.save_grade(first.item_id, AuditGrade(grader="alice", has_error=False, note=None))
    with pytest.raises(RunConflict):
        service.save_grade(second.item_id, AuditGrade(grader="alice", has_error=False, note=None))


def test_two_threads_racing_on_one_item_save_exactly_one_grade(audit_env):
    service = audit_env.make_service(make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2)))
    service.evaluate("run-race", BATCH_ID, MODE, [make_pair("pair-a"), make_pair("pair-b")])
    item = audit_env.audits.list_items("run-race")[0]
    barrier = Barrier(2)

    def save(grader: str) -> str:
        barrier.wait(timeout=5)
        try:
            service.save_grade(item.item_id, AuditGrade(grader=grader, has_error=False, note=None))
            return "ok"
        except RunConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = sorted(executor.map(save, ["alice", "bob"]))

    assert outcomes == ["conflict", "ok"]
    assert audit_env.audits.get_item(item.item_id).grader_key is not None


def test_two_threads_cannot_both_start_the_last_allowed_sample(audit_env):
    service = audit_env.make_service(
        make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2), max_samples=2)
    )
    pairs = [make_pair("pair-a"), make_pair("pair-b")]
    service.evaluate("run-started", BATCH_ID, MODE, pairs)
    started_item = audit_env.audits.list_items("run-started")[0]
    service.save_grade(started_item.item_id, AuditGrade(grader="alice", has_error=False, note=None))
    # Two more samples are drawn but not started; only one of them may start now.
    service.evaluate("run-contender-1", BATCH_ID, MODE, pairs)
    service.evaluate("run-contender-2", BATCH_ID, MODE, pairs)
    contenders = ("run-contender-1", "run-contender-2")
    items = {run_id: audit_env.audits.list_items(run_id)[0].item_id for run_id in contenders}
    barrier = Barrier(2)

    def save(run_id: str) -> str:
        barrier.wait(timeout=5)
        try:
            service.save_grade(items[run_id], AuditGrade(grader=f"grader-{run_id}", has_error=False, note=None))
            return "ok"
        except RunConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = sorted(executor.map(save, contenders))

    assert outcomes == ["conflict", "ok"]
    started = [
        run_id
        for run_id in contenders
        if any(item.grader_key is not None for item in audit_env.audits.list_items(run_id))
    ]
    assert len(started) == 1


def test_evaluate_without_audit_settings_has_no_conclusion(audit_env):
    service = audit_env.make_service(None)

    evaluation = service.evaluate("run-no-settings", BATCH_ID, MODE, [make_pair("pair-a")])

    assert len(evaluation.results) == 2
    for result in evaluation.results:
        assert result.passed is None
        assert result.numerator is None
        assert result.denominator is None
        assert result.upper_bound is None
        assert result.ceiling is None
        assert result.reason and "audit" in result.reason.lower()
    assert evaluation.agreement is None
    assert audit_env.audits.get_sample("run-no-settings") is None


def test_evaluate_refuses_to_draw_when_the_sample_limit_is_reached(audit_env):
    service = audit_env.make_service(
        make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2), max_samples=2)
    )
    pairs = [make_pair("pair-a"), make_pair("pair-b")]
    for run_id in ("run-started-1", "run-started-2"):
        service.evaluate(run_id, BATCH_ID, MODE, pairs)
        item = audit_env.audits.list_items(run_id)[0]
        service.save_grade(item.item_id, AuditGrade(grader=f"grader-{run_id}", has_error=False, note=None))

    evaluation = service.evaluate("run-blocked", BATCH_ID, MODE, pairs)

    for result in evaluation.results:
        assert result.passed is False
        assert result.numerator is None
        assert result.denominator is None
        assert result.reason and "sample" in result.reason.lower()
        assert "2" in re.findall(r"\d+", result.reason)
    assert evaluation.agreement is None
    assert audit_env.audits.get_sample("run-blocked") is None


def test_evaluate_draws_once_and_rejects_changed_pairs(audit_env):
    service = audit_env.make_service(make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2)))
    pairs = [make_pair("pair-a"), make_pair("pair-b")]

    service.evaluate("run-hash", BATCH_ID, MODE, pairs)
    sample = audit_env.audits.get_sample("run-hash")
    first_items = {item.item_id for item in audit_env.audits.list_items("run-hash")}

    # The same pairs read the saved sample back instead of drawing again.
    service.evaluate("run-hash", BATCH_ID, MODE, pairs)
    assert audit_env.audits.get_sample("run-hash").pairs_sha256 == sample.pairs_sha256
    assert {item.item_id for item in audit_env.audits.list_items("run-hash")} == first_items

    # The hash does not depend on the order of the input pairs.
    service.evaluate("run-reordered", BATCH_ID, MODE, pairs[::-1])
    assert audit_env.audits.get_sample("run-reordered").pairs_sha256 == sample.pairs_sha256

    # Pairs changed after the draw block the gate.
    changed = [pairs[0], pairs[1].model_copy(update={"answer_vietnamese": "Đáp án khác."})]
    evaluation = service.evaluate("run-hash", BATCH_ID, MODE, changed)
    for result in evaluation.results:
        assert result.passed is False
        assert result.reason and "new run" in result.reason.lower()


def test_evaluate_reports_progress_without_an_error_count_before_completion(audit_env):
    service = audit_env.make_service(
        make_settings(
            group_1=AuditGroupSettings(ceiling=0.03, sample_size=3),
            group_2=AuditGroupSettings(ceiling=0.05, sample_size=2),
        )
    )
    pairs = [make_pair(f"g1-{index}") for index in range(3)] + [make_pair(f"g2-{index}", group=2) for index in range(2)]
    service.evaluate("run-progress", BATCH_ID, MODE, pairs)
    items = audit_env.audits.list_items("run-progress")
    assert len(items) == 5
    # Two grades are saved, one of them an error grade.
    service.save_grade(items[0].item_id, AuditGrade(grader="alice", has_error=True, note="Wrong disease"))
    service.save_grade(items[1].item_id, AuditGrade(grader="bob", has_error=False, note=None))

    evaluation = service.evaluate("run-progress", BATCH_ID, MODE, pairs)

    for result in evaluation.results:
        assert result.passed is None
        assert result.numerator is None
        assert result.denominator is None
        assert result.upper_bound is None
        assert result.reason
        numbers = set(re.findall(r"\d+", result.reason))
        assert {"2", "5"} <= numbers
        assert "1" not in numbers
    # Both results carry the ceilings of the saved sample settings, without an error count yet.
    assert [result.ceiling for result in evaluation.results] == [0.03, 0.05]
    assert evaluation.agreement is None


def test_evaluate_complete_census_results_and_findings(audit_env):
    service = audit_env.make_service(
        make_settings(
            group_1=AuditGroupSettings(ceiling=0.3, sample_size=10),
            group_2=AuditGroupSettings(ceiling=0.05, sample_size=10),
        )
    )
    pairs = [make_pair(f"g1-{index}") for index in range(4)] + [make_pair(f"g2-{index}", group=2) for index in range(2)]
    service.evaluate("run-complete", BATCH_ID, MODE, pairs)
    error_item = next(item for item in audit_env.audits.list_items("run-complete") if item.pair_id == "g1-0")
    service.save_grade(error_item.item_id, AuditGrade(grader="alice", has_error=True, note="Wrong disease name"))
    grade_open_items(service, audit_env.audits, "run-complete", errors_by_pair={"g2-0": True})

    evaluation = service.evaluate("run-complete", BATCH_ID, MODE, pairs)

    assert [result.gate_id for result in evaluation.results] == ["error_rate_group_1", "error_rate_group_2"]
    group_1, group_2 = evaluation.results
    assert group_1.numerator == 1
    assert group_1.denominator == 4
    assert group_1.upper_bound == pytest.approx(0.25)
    assert group_1.ceiling == 0.3
    assert group_1.passed is True
    assert "Sampled 4 of 4" in group_1.reason
    assert len(group_1.findings) == 1
    finding = group_1.findings[0]
    assert finding.pair_id == "g1-0"
    assert "Wrong disease name" in finding.reason
    assert "alice" not in finding.reason
    assert group_2.numerator == 1
    assert group_2.denominator == 2
    assert group_2.upper_bound == pytest.approx(0.5)
    assert group_2.ceiling == 0.05
    assert group_2.passed is False
    assert evaluation.agreement is not None
    assert evaluation.agreement.double_graded == 0
    assert evaluation.agreement.raw_agreement is None
    assert evaluation.agreement.kappa is None


def test_evaluate_uses_the_settings_saved_in_the_sample(audit_env):
    drawn_settings = make_settings(
        confidence=0.95,
        group_1=AuditGroupSettings(ceiling=0.3, sample_size=5),
        group_2=AuditGroupSettings(ceiling=0.9, sample_size=5),
    )
    service = audit_env.make_service(drawn_settings)
    pairs = [make_pair(f"g1-{index}") for index in range(10)] + [make_pair("g2-0", group=2)]
    service.evaluate("run-settings", BATCH_ID, MODE, pairs)
    assert audit_env.audits.get_sample("run-settings").settings == drawn_settings
    group_1_items = [item for item in audit_env.audits.list_items("run-settings") if item.group == 1]
    assert len(group_1_items) == 5
    grade_open_items(service, audit_env.audits, "run-settings", errors_by_pair={group_1_items[0].pair_id: True})
    # A second service holds different current settings; the saved sample settings must win.
    other = audit_env.make_service(
        make_settings(
            confidence=0.5,
            group_1=AuditGroupSettings(ceiling=0.9, sample_size=1),
            group_2=AuditGroupSettings(ceiling=0.01, sample_size=1),
            double_graded_share=1.0,
            max_samples=1,
        )
    )

    evaluation = other.evaluate("run-settings", BATCH_ID, MODE, pairs)

    group_1, group_2 = evaluation.results
    assert group_1.numerator == 1
    assert group_1.denominator == 5
    assert group_1.ceiling == 0.3
    assert group_1.upper_bound == pytest.approx(calculate_hypergeometric_bound(1, 5, 10, 0.95))
    assert group_1.passed is False
    assert group_2.ceiling == 0.9
    assert group_2.upper_bound == pytest.approx(0.0)
    assert group_2.passed is True


def test_evaluate_passes_an_empty_group(audit_env):
    service = audit_env.make_service(make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2)))
    pairs = [make_pair("pair-a"), make_pair("pair-b")]
    service.evaluate("run-empty", BATCH_ID, MODE, pairs)
    grade_open_items(service, audit_env.audits, "run-empty")

    evaluation = service.evaluate("run-empty", BATCH_ID, MODE, pairs)

    group_1, group_2 = evaluation.results
    assert group_1.passed is True
    assert group_2.gate_id == "error_rate_group_2"
    assert group_2.numerator == 0
    assert group_2.denominator == 0
    assert group_2.upper_bound is None
    assert group_2.passed is True
    assert group_2.reason


def test_evaluate_reports_agreement_over_double_graded_pairs(audit_env):
    service = audit_env.make_service(
        make_settings(group_1=AuditGroupSettings(ceiling=0.9, sample_size=2), double_graded_share=1.0)
    )
    pairs = [make_pair("pair-a"), make_pair("pair-b")]
    service.evaluate("run-agreement", BATCH_ID, MODE, pairs)
    items = audit_env.audits.list_items("run-agreement")
    assert len(items) == 4
    by_pair = {}
    for item in items:
        by_pair.setdefault(item.pair_id, []).append(item)
    # pair-a: both graders find an error. pair-b: the two graders disagree.
    votes = {"pair-a": [True, True], "pair-b": [True, False]}
    for pair_id, pair_items in by_pair.items():
        for item, has_error in zip(pair_items, votes[pair_id], strict=True):
            service.save_grade(
                item.item_id, AuditGrade(grader=f"grader-{item.item_id}", has_error=has_error, note=None)
            )

    evaluation = service.evaluate("run-agreement", BATCH_ID, MODE, pairs)

    agreement = evaluation.agreement
    assert agreement is not None
    assert agreement.double_graded == 2
    assert agreement.raw_agreement == pytest.approx(0.5)
    assert agreement.kappa == pytest.approx(-1 / 3)
    # A pair with at least one error grade counts as an error pair.
    assert evaluation.results[0].numerator == 2


def test_evaluate_reports_on_the_saved_sample_when_another_machine_saved_first(audit_env):
    """Two machines draw for the same run: the first save wins, and evaluate reads that sample back."""
    run_id = "run-two-machines"
    pairs = [make_pair(f"pair-{index}") for index in range(4)]
    competing_pair = pairs[0]
    competing_item = AuditItem(
        item_id=uuid4(),
        run_id=run_id,
        pair_id=competing_pair.pair_id,
        group=1,
        question_english=competing_pair.question_english,
        answer_english=competing_pair.answer_english,
        question_vietnamese=competing_pair.question_vietnamese,
        answer_vietnamese=competing_pair.answer_vietnamese,
        image_id=competing_pair.image_id,
        image_reference=competing_pair.image_reference,
    )

    class CompetingRepository(AuditRepository):
        """A second machine saves its own sample between our draw and our save."""

        def __init__(self, pool):
            super().__init__(pool)
            self.saves = 0

        def create_sample(self, sample, items):
            self.saves += 1
            if self.saves == 1:
                # The other machine saved first: the same pairs hash, but only its own item.
                super().create_sample(sample, [competing_item])
            super().create_sample(sample, items)

    service = audit_env.make_service(
        make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2), double_graded_share=0.5),
        repository=CompetingRepository(audit_env.pool),
    )

    evaluation = service.evaluate(run_id, BATCH_ID, MODE, pairs)

    # Our own draw would have made 3 items; the saved sample holds the other machine's single item.
    saved_items = audit_env.audits.list_items(run_id)
    assert [item.item_id for item in saved_items] == [competing_item.item_id]
    for result in evaluation.results:
        assert result.passed is None
        assert "0 of 1" in (result.reason or "")


def test_list_open_lists_samples_with_open_grades_oldest_first(audit_env):
    service = audit_env.make_service(make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2)))
    pairs = [make_pair("pair-a"), make_pair("pair-b")]
    service.evaluate("run-open-1", BATCH_ID, MODE, pairs)
    service.evaluate("run-open-2", BATCH_ID, MODE, pairs)
    # Make the order deterministic: the second drawn sample is the older one.
    with audit_env.pool.connection() as connection:
        connection.execute(
            "UPDATE audit_samples SET created_at = %s WHERE run_id = %s",
            (datetime(2020, 1, 1, tzinfo=UTC), "run-open-2"),
        )
        connection.execute(
            "UPDATE audit_samples SET created_at = %s WHERE run_id = %s",
            (datetime(2021, 1, 1, tzinfo=UTC), "run-open-1"),
        )

    open_audits = service.list_open()

    assert [audit.run_id for audit in open_audits] == ["run-open-2", "run-open-1"]
    assert all(audit.progress == AuditProgress(graded=0, total=2) for audit in open_audits)
    assert all(audit.batch_id == BATCH_ID and audit.mode == MODE for audit in open_audits)


def test_list_open_omits_a_sample_that_cannot_start(audit_env):
    """A sample with no grade is omitted once max_samples other samples have started."""
    service = audit_env.make_service(
        make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2), max_samples=1)
    )
    pairs = [make_pair("pair-a"), make_pair("pair-b")]
    service.evaluate("run-started", BATCH_ID, MODE, pairs)
    service.evaluate("run-waiting", BATCH_ID, MODE, pairs)
    # Both samples have open grades and no saved grade, so both are listed.
    assert {audit.run_id for audit in service.list_open()} == {"run-started", "run-waiting"}

    item = audit_env.audits.list_items("run-started")[0]
    service.save_grade(item.item_id, AuditGrade(grader="alice", has_error=False, note=None))

    # run-started still has an open grade and is listed; run-waiting can never start, so it is omitted.
    assert [audit.run_id for audit in service.list_open()] == ["run-started"]


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def test_get_image_returns_the_file_and_its_media_type(audit_env, tmp_path):
    images_root = tmp_path / "images"
    images_root.mkdir()
    (images_root / "image-pair-a.png").write_bytes(PNG_BYTES)
    service = audit_env.make_service(
        make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2)), images_root=images_root
    )
    service.evaluate("run-image", BATCH_ID, MODE, [make_pair("pair-a"), make_pair("pair-b")])
    item = next(item for item in audit_env.audits.list_items("run-image") if item.pair_id == "pair-a")

    found = service.get_image(item.item_id)

    assert found is not None
    path, media_type = found
    assert path == images_root / "image-pair-a.png"
    assert media_type == "image/png"


def test_get_image_returns_none_when_the_file_is_missing(audit_env, tmp_path):
    images_root = tmp_path / "images"
    images_root.mkdir()
    service = audit_env.make_service(
        make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2)), images_root=images_root
    )
    service.evaluate("run-image", BATCH_ID, MODE, [make_pair("pair-a"), make_pair("pair-b")])
    item = audit_env.audits.list_items("run-image")[0]

    assert service.get_image(item.item_id) is None


def test_get_image_returns_none_without_an_images_root(audit_env):
    service = audit_env.make_service(make_settings(group_1=AuditGroupSettings(ceiling=0.03, sample_size=2)))
    service.evaluate("run-image", BATCH_ID, MODE, [make_pair("pair-a"), make_pair("pair-b")])
    item = audit_env.audits.list_items("run-image")[0]

    assert service.get_image(item.item_id) is None


def test_audit_grade_strips_the_grader_before_the_length_check():
    assert AuditGrade(grader="  alice  ", has_error=True, note=None).grader == "alice"
    assert AuditGrade(grader="x" * 100, has_error=True, note=None).grader == "x" * 100
    with pytest.raises(ValueError):
        AuditGrade(grader="   ", has_error=True, note=None)
    with pytest.raises(ValueError):
        AuditGrade(grader="x" * 101, has_error=True, note=None)


def test_audit_grade_strips_the_note_and_turns_empty_into_none():
    assert AuditGrade(grader="alice", has_error=True, note="  hi  ").note == "hi"
    assert AuditGrade(grader="alice", has_error=True, note="   ").note is None
    assert AuditGrade(grader="alice", has_error=True, note="x" * 2000).note == "x" * 2000
    with pytest.raises(ValueError):
        AuditGrade(grader="alice", has_error=True, note="x" * 2001)


def test_audit_grade_requires_a_strict_boolean_and_forbids_extra_fields():
    with pytest.raises(ValueError):
        AuditGrade(grader="alice", has_error=1, note=None)
    with pytest.raises(ValueError):
        AuditGrade(grader="alice", has_error="true", note=None)
    with pytest.raises(ValueError):
        AuditGrade(grader="alice", has_error=True, note=None, pair_id="pair-a")


def test_http_models_carry_only_the_allowed_fields():
    assert set(AuditItemView.model_fields) == {
        "item_id",
        "question_english",
        "answer_english",
        "question_vietnamese",
        "answer_vietnamese",
    }
    assert set(AuditAssignment.model_fields) == {"item", "progress", "waiting_for_others"}
    assert set(AuditProgress.model_fields) == {"graded", "total"}
    assert set(OpenAudit.model_fields) == {"run_id", "batch_id", "mode", "created_at", "progress"}


def test_gate_report_saved_without_the_audit_fields_still_loads():
    payload = json.dumps(
        {
            "gate_run_id": "gate_old",
            "run_id": "run-1",
            "batch_id": "batch-1",
            "created_at": "2025-01-01T00:00:00Z",
            "status": "ready_for_audit",
            "counts_by_status": {"pass": 3},
            "results": [
                {
                    "gate_id": "one_result_per_pair",
                    "numerator": 0,
                    "denominator": 3,
                    "passed": True,
                    "reason": None,
                    "findings": [],
                }
            ],
        }
    )

    report = BatchGateReport.model_validate_json(payload)

    assert report.agreement is None
    assert report.results[0].upper_bound is None
    assert report.results[0].ceiling is None
