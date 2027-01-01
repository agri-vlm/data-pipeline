"""Unit tests for the deterministic batch gate and its persisted report."""

import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import duckdb
import pytest

from src.audits.service import AuditEvaluation
from src.calibration.calibration_runs import CalibrationRuns
from src.datasets.schema import SelectionRequest
from src.datasets.service import DatasetService
from src.datasets.store import DatasetStore
from src.ingestion.curated_pair import CuratedColumns
from src.reviews.schema import ReviewEvidence, ReviewItem
from src.runs.checkpoints import Checkpoints
from src.runs.schema import RunCheckpoint, RunRequest, RunSummary
from src.translation.schema import TranslatedPair, VietnamesePair
from src.validation.gate import BatchGateService
from src.validation.schema import GateFinding, GateResult, PairVerdict, PersistedRuleFlag, VerdictRoute, VerdictStatus

RUN_ID = "run1"
MODE = "dry_run"
COLUMNS = (
    "qa_id, image_id, split_group_id, split, question_category, question, answer, answer_type,"
    " crop, disease, category, severity"
)


class FakeReviews:
    """Stand-in for ReviewService with the same load_decisions method."""

    def __init__(self, items: list[ReviewItem]) -> None:
        self.items = items

    def load_decisions(self, run_id: str) -> dict[tuple[str, int], ReviewItem]:
        return {(item.target_ids[0], item.evidence.pair.attempt): item for item in self.items}


class FakeAudits:
    """Stand-in for AuditService that records the evaluate calls and returns a canned evaluation."""

    def __init__(self, evaluation: AuditEvaluation | None = None) -> None:
        self.evaluation = evaluation
        self.calls = []

    def evaluate(self, run_id, batch_id, mode, pairs):
        self.calls.append((run_id, batch_id, mode, pairs))
        return self.evaluation


def write_source(path, rows) -> None:
    columns = ", ".join(f"{name} VARCHAR" for name in COLUMNS.split(", "))
    with duckdb.connect() as connection:
        connection.execute(f"CREATE TABLE pairs ({columns})")
        connection.executemany("INSERT INTO pairs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        connection.execute(f"COPY pairs TO '{path}' (FORMAT PARQUET)")


def row(pair_id, **overrides):
    """One Curated English row. Shared images keep the same group and labels."""
    values = {
        "qa_id": pair_id,
        "image_id": f"img-{pair_id}",
        "split_group_id": f"grp-{pair_id}",
        "split": "validation",
        "question_category": "diagnosis",
        "question": f"What is {pair_id}?",
        "answer": f"Answer {pair_id}",
        "answer_type": None,
        "crop": "tea",
        "disease": "rust",
        "category": "disease",
        "severity": "mild",
    }
    values.update(overrides)
    return tuple(values[name] for name in COLUMNS.split(", "))


def make_env(tmp_path, rows):
    source = tmp_path / "source.parquet"
    write_source(source, rows)
    checkpoints = Checkpoints(tmp_path / "api-runs")
    datasets = DatasetService(
        DatasetStore(tmp_path / "datasets", CuratedColumns()), checkpoints, CalibrationRuns(tmp_path / "calibration")
    )
    dataset = datasets.import_dataset(source.read_bytes())
    summary = datasets.select_pairs(
        SelectionRequest(dataset_id=dataset.dataset_id, sample_size=len(rows), seed=1, method="all"), save=True
    )
    selection = datasets.get_selection(summary.selection_id)
    _, pairs = datasets.load_selection_pairs(summary.selection_id)
    return SimpleNamespace(
        tmp_path=tmp_path,
        source=source,
        datasets=datasets,
        dataset=dataset,
        selection=selection,
        selection_id=summary.selection_id,
        curated={pair.pair_id: pair for pair in pairs},
        checkpoints=checkpoints,
    )


@pytest.fixture
def env(tmp_path):
    return make_env(tmp_path, [row(f"p{n}") for n in range(1, 5)])


def translated(env, pair_id, *, attempt=1, question_vi=None, answer_vi=None, **overrides):
    data = env.curated[pair_id].model_dump()
    data.update(overrides)
    return TranslatedPair(
        **data,
        run_id=RUN_ID,
        batch_id=env.selection_id,
        question_vietnamese=question_vi or f"Câu hỏi {pair_id}?",
        answer_vietnamese=answer_vi or f"Trả lời {pair_id}.",
        attempt=attempt,
    )


def verdict(pair, *, status=VerdictStatus.PASS, route=VerdictRoute.PASS, policy_version="val-v1", rule_flags=()):
    return PairVerdict(
        **pair.model_dump(),
        policy_version=policy_version,
        rule_flags=list(rule_flags),
        judges_skipped=False,
        judge_votes=[],
        route=route,
        status=status,
        validation_feedback="Fix the answer" if status is VerdictStatus.REPAIR else None,
    )


def decision(env, raw, label, *, edited=None):
    return ReviewItem(
        run_id=RUN_ID,
        target_ids=[raw.pair_id],
        priority="P2",
        evidence=ReviewEvidence(pair=raw),
        label=label,
        edited_pair=edited,
    )


def write_run(env, verdicts, *, translations=None, validation_policy=None, truncate=False):
    """Write a completed run checkpoint and its stage artifacts, like a finished worker leaves them."""
    pair_ids = env.selection.pair_ids
    summary = RunSummary(
        run_id=RUN_ID,
        selection_id=env.selection_id,
        mode=MODE,
        status="completed",
        started_at=datetime.now(UTC),
        dataset_id=env.dataset.dataset_id,
        total_pairs=len(pair_ids),
        processing_size=2,
        policy_version=None,
    )
    request = RunRequest(run_id=RUN_ID, selection_id=env.selection_id, mode=MODE, processing_size=2, auto_repair=False)
    env.checkpoints.root.mkdir(parents=True, exist_ok=True)
    env.checkpoints.save(
        RunCheckpoint(
            request=request,
            summary=summary,
            dataset_id=env.dataset.dataset_id,
            source=env.selection.source,
            pair_ids=pair_ids,
        )
    )
    directory = env.checkpoints.root / MODE / RUN_ID
    directory.mkdir(parents=True, exist_ok=True)
    policy_bytes = json.dumps({"policy_version": "t-v1"}).encode()
    (directory / "translation-policy.json").write_bytes(policy_bytes)
    policy_sha256 = hashlib.sha256(policy_bytes).hexdigest()
    translation_fields = set(TranslatedPair.model_fields)
    rows = (
        translations
        if translations is not None
        else [TranslatedPair(**item.model_dump(include=translation_fields)) for item in verdicts]
    )
    (directory / "translations.jsonl").write_text(
        "".join(item.model_dump_json(exclude_none=True) + "\n" for item in rows), encoding="utf-8"
    )
    policy = (
        validation_policy
        if validation_policy is not None
        else {
            "policy_version": "val-v1",
            "translation_policy_sha256": policy_sha256,
        }
    )
    (directory / "validation-policy.json").write_text(json.dumps(policy), encoding="utf-8")
    content = "".join(item.model_dump_json(exclude_none=True) + "\n" for item in verdicts)
    (directory / "validations.jsonl").write_text(content.rstrip("\n") if truncate else content, encoding="utf-8")
    return summary


def service(env, items=()):
    return BatchGateService(env.checkpoints, env.datasets, FakeReviews(items) if items else None)


def by_id(report):
    return {result.gate_id: result for result in report.results}


def passing_verdicts(env):
    return [verdict(translated(env, pair_id)) for pair_id in env.selection.pair_ids]


def test_ready_for_audit_with_mixed_final_statuses(env):
    """Sample R: 0/4 on check one_result_per_pair when three pairs survive and one pair was rejected."""
    raw = {pair_id: translated(env, pair_id) for pair_id in env.selection.pair_ids}
    verdicts = [
        verdict(raw["p1"]),
        verdict(raw["p2"]),
        verdict(raw["p3"], status=VerdictStatus.PENDING, route=VerdictRoute.HUMAN),
        verdict(raw["p4"], status=VerdictStatus.PENDING, route=VerdictRoute.HUMAN),
    ]
    items = [decision(env, verdicts[2], "accepted"), decision(env, verdicts[3], "rejected")]
    summary = write_run(env, verdicts)

    report = service(env, items).run_gate(RUN_ID)

    assert report.status == "ready_for_audit"
    assert report.batch_id == env.selection_id
    assert report.counts_by_status == {VerdictStatus.PASS: 2, VerdictStatus.ACCEPTED: 1, VerdictStatus.REJECTED: 1}
    results = by_id(report)
    assert (
        results["one_result_per_pair"].numerator,
        results["one_result_per_pair"].denominator,
        results["one_result_per_pair"].passed,
    ) == (0, 4, True)
    assert [result.gate_id for result in report.results] == [
        "one_result_per_pair",
        "same_english_source",
        "checked_text_unchanged",
        "no_incorrect_merges",
        "error_rate_group_1",
        "error_rate_group_2",
    ]
    assert all(result.passed is True for result in report.results[:4])
    # No audits service is wired, so both audit results wait for REVIEW_DATABASE_URL.
    for result in report.results[4:]:
        assert result.passed is None
        assert result.numerator is None and result.denominator is None
        assert "REVIEW_DATABASE_URL" in (result.reason or "")
    saved = env.checkpoints.read_gate_reports(summary)
    assert [saved_report.gate_run_id for saved_report in saved] == [report.gate_run_id]
    assert (env.checkpoints.root / MODE / RUN_ID / "gate-reports" / f"{report.gate_run_id}.json").is_file()
    assert not list(env.checkpoints.root.glob("gate_*.json"))


def test_pending_pair_blocks_completeness_and_skips_the_other_checks(env):
    verdicts = passing_verdicts(env)
    verdicts[1] = verdict(translated(env, "p2"), status=VerdictStatus.PENDING, route=VerdictRoute.HUMAN)
    summary = write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    assert report.status == "blocked"
    results = by_id(report)
    first = results["one_result_per_pair"]
    assert (first.numerator, first.denominator, first.passed) == (1, 4, False)
    assert first.findings[0].pair_id == "p2"
    assert "pending human review" in first.findings[0].reason
    for gate_id in ("same_english_source", "checked_text_unchanged", "no_incorrect_merges"):
        skipped = results[gate_id]
        assert skipped.passed is None
        assert skipped.numerator is None and skipped.denominator is None
        assert skipped.reason == "Skipped because check one_result_per_pair failed."
    # The failed deterministic check appends both audit results without drawing a sample.
    assert [result.gate_id for result in report.results[4:]] == ["error_rate_group_1", "error_rate_group_2"]
    for result in report.results[4:]:
        assert result.passed is None
        assert result.numerator is None and result.denominator is None
        assert "deterministic" in (result.reason or "").lower()
    assert len(env.checkpoints.read_gate_reports(summary)) == 1


def test_repair_pair_names_the_auto_repair_fix(env):
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1"), status=VerdictStatus.REPAIR, route=VerdictRoute.REPAIR)
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    finding = by_id(report)["one_result_per_pair"].findings[0]
    assert finding.pair_id == "p1"
    assert "auto_repair" in finding.reason


def test_missing_pair_reports_its_curated_group(env):
    write_run(env, passing_verdicts(env)[:3])

    report = service(env).run_gate(RUN_ID)

    finding = by_id(report)["one_result_per_pair"].findings[0]
    assert finding.pair_id == "p4"
    assert finding.group_id == env.curated["p4"].group_id
    assert finding.reason == "Missing validation verdict"


def test_rejection_without_a_review_decision_fails_completeness(env):
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1"), status=VerdictStatus.REJECTED, route=VerdictRoute.HUMAN)
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    finding = by_id(report)["one_result_per_pair"].findings[0]
    assert finding.pair_id == "p1"
    assert "no matching review decision" in finding.reason


def test_acceptance_without_a_review_decision_fails_checked_text(env):
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1"), status=VerdictStatus.ACCEPTED, route=VerdictRoute.HUMAN)
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    results = by_id(report)
    assert results["one_result_per_pair"].passed is True
    assert results["checked_text_unchanged"].passed is False
    assert "no matching review decision" in results["checked_text_unchanged"].findings[0].reason


def test_tampered_parquet_fails_english_source_with_the_exact_error(env):
    write_run(env, passing_verdicts(env))
    snapshot = env.tmp_path / "datasets" / f"{env.dataset.dataset_id}.parquet"
    snapshot.write_bytes(snapshot.read_bytes() + b" ")

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["same_english_source"]
    assert (result.numerator, result.denominator, result.passed) == (4, 4, False)
    assert result.reason == "Snapshot or selection changed on disk"


def test_changed_column_mapping_fails_english_source_with_the_exact_error(env):
    write_run(env, passing_verdicts(env))
    other = DatasetService(
        DatasetStore(env.tmp_path / "datasets", CuratedColumns(pair_id="id")),
        env.checkpoints,
        CalibrationRuns(env.tmp_path / "calibration"),
    )

    report = BatchGateService(env.checkpoints, other).run_gate(RUN_ID)

    result = by_id(report)["same_english_source"]
    assert result.passed is False
    assert result.reason == "The curated column mapping changed. Confirm a new selection."


@pytest.mark.parametrize(
    "field, value",
    [
        ("split", "train"),
        ("group_id", "grp-other"),
        ("image_id", "img-other"),
        ("question_english", "Changed question"),
        ("answer_english", "Changed answer"),
    ],
)
def test_verdict_fields_that_differ_from_curated_are_named(env, field, value):
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1", **{field: value}))
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["same_english_source"]
    assert result.passed is False
    assert result.numerator == 1
    assert result.findings[0].pair_id == "p1"
    assert field in result.findings[0].reason


def test_labels_that_differ_from_curated_are_named(env):
    verdicts = passing_verdicts(env)
    labels = {**env.curated["p1"].labels.model_dump(), "disease": "blight"}
    verdicts[0] = verdict(translated(env, "p1", labels=labels))
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    finding = by_id(report)["same_english_source"].findings[0]
    assert finding.pair_id == "p1"
    assert "labels" in finding.reason


def test_verdict_for_an_unknown_pair_fails_english_source(env):
    verdicts = passing_verdicts(env)
    verdicts.append(verdict(translated(env, "p1").model_copy(update={"pair_id": "pX"})))
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["same_english_source"]
    assert result.passed is False
    assert any(finding.pair_id == "pX" and "outside the run selection" in finding.reason for finding in result.findings)


def test_edited_translation_fails_checked_text(env):
    verdicts = passing_verdicts(env)
    translations = [TranslatedPair(**item.model_dump(include=set(TranslatedPair.model_fields))) for item in verdicts]
    translations[0] = translations[0].model_copy(update={"answer_vietnamese": "Câu trả lời đã sửa"})
    write_run(env, verdicts, translations=translations)

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["checked_text_unchanged"]
    assert result.passed is False
    assert (result.numerator, result.denominator) == (1, 4)
    assert result.findings[0].pair_id == "p1"
    assert "answer_vietnamese" in result.findings[0].reason


def test_missing_translation_policy_hash_fails_checked_text(env):
    write_run(env, passing_verdicts(env), validation_policy={"policy_version": "val-v1"})

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["checked_text_unchanged"]
    assert (result.numerator, result.denominator, result.passed) == (4, 4, False)
    assert "does not record the translation policy hash" in result.reason


def test_changed_translation_policy_fails_checked_text(env):
    write_run(
        env,
        passing_verdicts(env),
        validation_policy={"policy_version": "val-v1", "translation_policy_sha256": "0" * 64},
    )

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["checked_text_unchanged"]
    assert (result.numerator, result.denominator, result.passed) == (4, 4, False)
    assert result.reason == "The translation policy changed after validation"


def test_mismatched_policy_version_fails_checked_text(env):
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1"), policy_version="val-v2")
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["checked_text_unchanged"]
    assert result.passed is False
    assert "policy_version" in result.findings[0].reason


def test_tampered_verdict_after_review_passes_completeness_but_fails_checked_text(env):
    reviewed = verdict(translated(env, "p1"), status=VerdictStatus.PENDING, route=VerdictRoute.HUMAN)
    verdicts = [reviewed, *passing_verdicts(env)[1:]]
    items = [decision(env, reviewed, "accepted")]
    summary = write_run(env, verdicts)
    # An attacker rewrites the saved verdict after the reviewer decided on it.
    directory = env.checkpoints.root / MODE / RUN_ID
    tampered = reviewed.model_copy(update={"answer_vietnamese": "Câu trả lời giả"})
    lines = (directory / "validations.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
    lines[0] = tampered.model_dump_json(exclude_none=True) + "\n"
    (directory / "validations.jsonl").write_text("".join(lines), encoding="utf-8")

    report = service(env, items).run_gate(RUN_ID)

    results = by_id(report)
    assert results["one_result_per_pair"].passed is True
    assert results["checked_text_unchanged"].passed is False
    reasons = " ".join(finding.reason for finding in results["checked_text_unchanged"].findings)
    assert "changed after the human decision" in reasons
    assert len(env.checkpoints.read_gate_reports(summary)) == 1


def test_valid_accept_keeps_its_old_blocking_flag(env):
    """The gate does not run the pair rules again, so a restored image does not block the batch."""
    flag = PersistedRuleFlag(rule="input", details=("image unreadable",), severity="blocking", field="input")
    reviewed = verdict(
        translated(env, "p1"), status=VerdictStatus.PENDING, route=VerdictRoute.HUMAN, rule_flags=[flag]
    ).model_copy(update={"judges_skipped": True})
    verdicts = [reviewed, *passing_verdicts(env)[1:]]
    items = [decision(env, reviewed, "accepted")]
    write_run(env, verdicts)

    report = service(env, items).run_gate(RUN_ID)

    assert report.status == "ready_for_audit"


def test_attempt_two_repair_passes_checked_text(env):
    first = verdict(translated(env, "p1", attempt=1), status=VerdictStatus.REPAIR, route=VerdictRoute.REPAIR)
    second = verdict(translated(env, "p1", attempt=2, answer_vi="Trả lời đã sửa."))
    write_run(env, [first, second, *passing_verdicts(env)[1:]])

    report = service(env).run_gate(RUN_ID)

    assert report.status == "ready_for_audit"
    result = by_id(report)["checked_text_unchanged"]
    assert (result.numerator, result.denominator, result.passed) == (0, 4, True)


def shared_image_rows():
    """Two pairs on one image, and two more on a second image."""
    shared = {"image_id": "img-a", "split_group_id": "grp-a"}
    other = {"image_id": "img-b", "split_group_id": "grp-b"}
    return [
        row("p1", **shared),
        row("p2", **shared),
        row("p3", **other),
        row("p4", **other),
    ]


def test_conflicting_answers_on_one_image_fail_no_incorrect_merges(tmp_path):
    env = make_env(tmp_path, shared_image_rows())
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1", question_vi="Bệnh gì?", answer_vi="Đốm lá."))
    verdicts[1] = verdict(translated(env, "p2", question_vi="bệnh gì", answer_vi="Cháy lá."))
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["no_incorrect_merges"]
    assert result.passed is False
    assert (result.numerator, result.denominator) == (2, 4)
    assert {finding.pair_id for finding in result.findings} == {"p1", "p2"}


def test_unicode_and_punctuation_normalize_but_diacritics_stay_distinct(tmp_path):
    env = make_env(tmp_path, shared_image_rows())
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1", question_vi="ĐỐM  LA\u0301 đỏ?", answer_vi="Áp dụng 1."))
    verdicts[1] = verdict(translated(env, "p2", question_vi="đốm lá đỏ", answer_vi="Áp dụng 2."))
    # Without the diacritic the questions stay distinct, so different answers do not conflict.
    verdicts[2] = verdict(translated(env, "p3", question_vi="dom la do", answer_vi="Khác 1."))
    verdicts[3] = verdict(translated(env, "p4", question_vi="đốm lá đỏ", answer_vi="Khác 2."))
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["no_incorrect_merges"]
    assert result.passed is False
    assert {finding.pair_id for finding in result.findings} == {"p1", "p2"}


def test_rejected_pairs_do_not_conflict(tmp_path):
    env = make_env(tmp_path, shared_image_rows())
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1", question_vi="Bệnh gì?", answer_vi="Đốm lá."))
    rejected = verdict(
        translated(env, "p2", question_vi="Bệnh gì?", answer_vi="Cháy lá."),
        status=VerdictStatus.PENDING,
        route=VerdictRoute.HUMAN,
    )
    verdicts[1] = rejected
    write_run(env, verdicts)

    report = service(env, [decision(env, rejected, "rejected")]).run_gate(RUN_ID)

    assert report.status == "ready_for_audit"


def test_long_closed_descriptions_mapping_to_one_answer_do_not_fail(tmp_path):
    """Sub-rule B checks labels only, so two different long descriptions may share a Vietnamese answer."""
    rows = [
        row("p1", answer="The leaf shows small brown spots", answer_type="closed"),
        row("p2", answer="The leaf has tiny brown lesions", answer_type="closed"),
        row("p3"),
        row("p4"),
    ]
    env = make_env(tmp_path, rows)
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1", answer_vi="Có đốm nâu."))
    verdicts[1] = verdict(translated(env, "p2", answer_vi="có đốm nâu"))
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    assert by_id(report)["no_incorrect_merges"].passed is True


def test_space_before_punctuation_still_detects_conflicting_answers(tmp_path):
    env = make_env(tmp_path, shared_image_rows())
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1", question_vi="Bệnh gì ?", answer_vi="Đốm lá."))
    verdicts[1] = verdict(translated(env, "p2", question_vi="Bệnh gì", answer_vi="Cháy lá."))
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["no_incorrect_merges"]
    assert result.passed is False
    assert {finding.pair_id for finding in result.findings} == {"p1", "p2"}


def test_unicode_line_separator_in_verdict_and_translation_passes(env):
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1", answer_vi="Đốm\u2028lá."))
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    assert report.status == "ready_for_audit"


def test_duplicate_verdict_fails_completeness_and_names_pair_and_attempt(env):
    verdicts = passing_verdicts(env)
    write_run(env, [*verdicts, verdicts[0]])

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["one_result_per_pair"]
    assert result.passed is False
    assert "p1" in (result.reason or "")
    assert "attempt 1" in (result.reason or "")


def test_corrupt_gate_report_file_is_skipped_on_read(env):
    write_run(env, passing_verdicts(env))
    valid = service(env).run_gate(RUN_ID)
    summary = env.checkpoints.get_summary(RUN_ID)
    assert summary is not None
    corrupt = env.checkpoints.root / MODE / RUN_ID / "gate-reports" / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")

    reports = env.checkpoints.read_gate_reports(summary)

    assert [item.gate_run_id for item in reports] == [valid.gate_run_id]


def test_selection_mismatch_with_checkpoint_fails_english_source(env):
    write_run(env, passing_verdicts(env))
    checkpoint = env.checkpoints.load(RUN_ID)
    assert checkpoint is not None
    checkpoint.pair_ids = [*checkpoint.pair_ids[:-1]]
    env.checkpoints.save(checkpoint)

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["same_english_source"]
    assert result.passed is False
    assert "selection" in (result.reason or "").lower()


def test_distinct_label_answers_merged_into_one_vietnamese_answer_fail(tmp_path):
    rows = [
        row("p1", answer="rust", answer_type="closed", disease="rust"),
        row("p2", answer="blight", answer_type="closed", disease="blight"),
        row("p3"),
        row("p4"),
    ]
    env = make_env(tmp_path, rows)
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1", answer_vi="Bệnh hại."))
    verdicts[1] = verdict(translated(env, "p2", answer_vi="bệnh hại"))
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["no_incorrect_merges"]
    assert result.passed is False
    assert (result.numerator, result.denominator) == (2, 4)
    assert {finding.pair_id for finding in result.findings} == {"p1", "p2"}
    assert all("merged into one Vietnamese answer" in finding.reason for finding in result.findings)


def test_pair_that_breaks_both_merge_rules_counts_once(tmp_path):
    rows = [
        row("p1", image_id="shared", split_group_id="grp", answer="rust", answer_type="closed"),
        row("p2", image_id="shared", split_group_id="grp"),
        row("p3", answer="scab", answer_type="closed", disease="scab"),
        row("p4"),
    ]
    env = make_env(tmp_path, rows)
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1", question_vi="Bệnh gì?", answer_vi="Gỉ sắt."))
    verdicts[1] = verdict(translated(env, "p2", question_vi="Bệnh gì?", answer_vi="Cháy lá."))
    verdicts[2] = verdict(translated(env, "p3", answer_vi="Gỉ sắt."))
    write_run(env, verdicts)

    report = service(env).run_gate(RUN_ID)

    result = by_id(report)["no_incorrect_merges"]
    assert sorted(finding.pair_id for finding in result.findings) == ["p1", "p1", "p2", "p3"]
    assert (result.numerator, result.denominator) == (3, 4)


def test_edited_text_is_checked_by_no_incorrect_merges(tmp_path):
    """Without the human edit the two answers would conflict; the edit resolves the conflict."""
    env = make_env(tmp_path, shared_image_rows())
    verdicts = passing_verdicts(env)
    verdicts[0] = verdict(translated(env, "p1", question_vi="Bệnh gì?", answer_vi="Đốm lá."))
    reviewed = verdict(
        translated(env, "p2", question_vi="Bệnh gì?", answer_vi="Cháy lá."),
        status=VerdictStatus.PENDING,
        route=VerdictRoute.HUMAN,
    )
    verdicts[1] = reviewed
    write_run(env, verdicts)
    edited = VietnamesePair(question_vietnamese="Bệnh gì?", answer_vietnamese="Đốm lá.")

    report = service(env, [decision(env, reviewed, "accepted", edited=edited)]).run_gate(RUN_ID)

    assert report.status == "ready_for_audit"


def test_all_rejected_batch_is_blocked_without_surviving_pairs(env):
    verdicts = [
        verdict(translated(env, pair_id), status=VerdictStatus.PENDING, route=VerdictRoute.HUMAN)
        for pair_id in env.selection.pair_ids
    ]
    items = [decision(env, item, "rejected") for item in verdicts]
    write_run(env, verdicts)

    report = service(env, items).run_gate(RUN_ID)

    assert report.status == "blocked"
    results = by_id(report)
    assert (results["one_result_per_pair"].numerator, results["one_result_per_pair"].passed) == (0, True)
    assert results["same_english_source"].passed is True
    for gate_id in ("checked_text_unchanged", "no_incorrect_merges"):
        skipped = results[gate_id]
        assert (skipped.numerator, skipped.denominator, skipped.passed) == (0, 0, None)
        assert skipped.reason == "No surviving pairs to check."


def test_truncated_validations_file_blocks_and_persists_the_report(env):
    summary = write_run(env, passing_verdicts(env), truncate=True)

    report = service(env).run_gate(RUN_ID)

    assert report.status == "blocked"
    first = by_id(report)["one_result_per_pair"]
    assert (first.numerator, first.denominator, first.passed) == (4, 4, False)
    assert "Truncated" in first.reason
    saved = env.checkpoints.read_gate_reports(summary)
    assert [item.gate_run_id for item in saved] == [report.gate_run_id]
    assert saved[0].status == "blocked"


def test_unknown_run_raises_key_error_without_a_lock_file(env):
    with pytest.raises(KeyError):
        service(env).run_gate("missing")
    assert not (env.checkpoints.root / "missing.lock").exists()


def test_gate_without_an_audits_service_names_the_database_url(env):
    write_run(env, passing_verdicts(env))

    report = service(env).run_gate(RUN_ID)

    assert report.status == "ready_for_audit"
    assert [result.gate_id for result in report.results[4:]] == ["error_rate_group_1", "error_rate_group_2"]
    for result in report.results[4:]:
        assert result.passed is None
        assert result.numerator is None and result.denominator is None
        assert "REVIEW_DATABASE_URL" in (result.reason or "")


def test_failed_deterministic_check_draws_no_sample(env):
    audits = FakeAudits()
    verdicts = passing_verdicts(env)
    verdicts[1] = verdict(translated(env, "p2"), status=VerdictStatus.PENDING, route=VerdictRoute.HUMAN)
    write_run(env, verdicts)

    report = BatchGateService(env.checkpoints, env.datasets, None, audits).run_gate(RUN_ID)

    assert report.status == "blocked"
    assert audits.calls == []
    assert [result.gate_id for result in report.results[4:]] == ["error_rate_group_1", "error_rate_group_2"]
    for result in report.results[4:]:
        assert result.passed is None
        assert "deterministic" in (result.reason or "").lower()


def audit_evaluation(passed) -> AuditEvaluation:
    return AuditEvaluation(
        results=[
            GateResult(gate_id="error_rate_group_1", numerator=0, denominator=4, passed=passed, reason="Group 1."),
            GateResult(gate_id="error_rate_group_2", numerator=0, denominator=0, passed=passed, reason="Group 2."),
        ],
        agreement=None,
    )


@pytest.mark.parametrize(
    ("audit_passed", "status"),
    [(True, "passed"), (False, "blocked"), (None, "ready_for_audit")],
)
def test_gate_status_follows_the_audit_results(env, audit_passed, status):
    audits = FakeAudits(audit_evaluation(audit_passed))
    write_run(env, passing_verdicts(env))

    report = BatchGateService(env.checkpoints, env.datasets, None, audits).run_gate(RUN_ID)

    assert report.status == status
    assert [result.gate_id for result in report.results] == [
        "one_result_per_pair",
        "same_english_source",
        "checked_text_unchanged",
        "no_incorrect_merges",
        "error_rate_group_1",
        "error_rate_group_2",
    ]


def test_gate_passes_the_group_mapping_and_the_effective_text_to_the_audit(env):
    first_repair = verdict(translated(env, "p2", attempt=1), status=VerdictStatus.REPAIR, route=VerdictRoute.REPAIR)
    second_pass = verdict(translated(env, "p2", attempt=2, answer_vi="Trả lời đã sửa."))
    reviewed = verdict(translated(env, "p3"), status=VerdictStatus.PENDING, route=VerdictRoute.HUMAN)
    verdicts = [
        verdict(translated(env, "p1")),
        first_repair,
        second_pass,
        reviewed,
        verdict(translated(env, "p4")),
    ]
    edited = VietnamesePair(question_vietnamese="Câu hỏi đã sửa?", answer_vietnamese="Trả lời đã sửa.")
    items = [decision(env, reviewed, "accepted", edited=edited)]
    write_run(env, verdicts)
    audits = FakeAudits(audit_evaluation(True))

    report = BatchGateService(env.checkpoints, env.datasets, FakeReviews(items), audits).run_gate(RUN_ID)

    assert report.status == "passed"
    assert len(audits.calls) == 1
    run_id, batch_id, mode, pairs = audits.calls[0]
    assert (run_id, batch_id, mode) == (RUN_ID, env.selection_id, MODE)
    by_pair = {pair.pair_id: pair for pair in pairs}
    assert set(by_pair) == {"p1", "p2", "p3", "p4"}
    # Group 1 is a pass at attempt 1; group 2 is a pass at attempt 2 and every accepted pair.
    assert by_pair["p1"].group == 1 and by_pair["p1"].accepted is False
    assert by_pair["p4"].group == 1 and by_pair["p4"].accepted is False
    assert by_pair["p2"].group == 2 and by_pair["p2"].accepted is False
    assert by_pair["p3"].group == 2 and by_pair["p3"].accepted is True
    # The Vietnamese text is the effective text, with the human edit included.
    assert by_pair["p3"].question_vietnamese == "Câu hỏi đã sửa?"
    assert by_pair["p3"].answer_vietnamese == "Trả lời đã sửa."
    assert by_pair["p1"].question_vietnamese == "Câu hỏi p1?"


def test_audit_findings_gain_the_group_id_from_the_verdict(env):
    evaluation = AuditEvaluation(
        results=[
            GateResult(
                gate_id="error_rate_group_1",
                numerator=1,
                denominator=4,
                passed=False,
                reason="Sampled 4 of 4 pairs.",
                findings=[GateFinding(pair_id="p1", reason="Error found.")],
                upper_bound=0.5,
                ceiling=0.3,
            ),
            GateResult(
                gate_id="error_rate_group_2", numerator=0, denominator=0, passed=True, reason="The group has no pairs."
            ),
        ],
        agreement=None,
    )
    audits = FakeAudits(evaluation)
    write_run(env, passing_verdicts(env))

    report = BatchGateService(env.checkpoints, env.datasets, None, audits).run_gate(RUN_ID)

    assert report.status == "blocked"
    finding = report.results[4].findings[0]
    assert finding.pair_id == "p1"
    assert finding.group_id == env.curated["p1"].group_id
    assert report.results[4].upper_bound == 0.5
    assert report.results[4].ceiling == 0.3
