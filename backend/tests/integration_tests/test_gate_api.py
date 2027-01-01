"""Integration tests for the batch gate routes through the real app."""

import hashlib
import json
from datetime import UTC, datetime

import duckdb
import psycopg
import pytest
from fastapi.testclient import TestClient

from src.app_config import app_config
from src.main import app
from src.runs.checkpoints import Checkpoints
from src.runs.schema import RunCheckpoint, RunRequest, RunSummary
from src.translation.schema import TranslatedPair
from src.validation.schema import PairVerdict, VerdictRoute, VerdictStatus

URL = "/api/v1/runs"
RUN_ID = "gated"
MODE = "dry_run"
COLUMNS = (
    "qa_id, image_id, split_group_id, split, question_category, question, answer, answer_type,"
    " crop, disease, category, severity"
)


def write_source(path, pair_ids) -> None:
    columns = ", ".join(f"{name} VARCHAR" for name in COLUMNS.split(", "))
    rows = [
        (
            pair_id,
            f"img-{pair_id}",
            f"grp-{pair_id}",
            "validation",
            "diagnosis",
            f"What is {pair_id}?",
            f"Answer {pair_id}",
            None,
            "tea",
            "rust",
            "disease",
            "mild",
        )
        for pair_id in pair_ids
    ]
    with duckdb.connect() as connection:
        connection.execute(f"CREATE TABLE pairs ({columns})")
        connection.executemany("INSERT INTO pairs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        connection.execute(f"COPY pairs TO '{path}' (FORMAT PARQUET)")


@pytest.fixture
def client(tmp_path, monkeypatch):
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(f"app: {{data_dir: {tmp_path / 'data'}}}\n", encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", config_path)
    with TestClient(app) as test_client:
        source = tmp_path / "source.parquet"
        write_source(source, ["p1", "p2", "p3", "p4"])
        response = test_client.post(
            "/api/v1/datasets/import?name=gate",
            content=source.read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200, response.text
        dataset_id = response.json()["dataset_id"]
        response = test_client.post(
            "/api/v1/selections",
            json={"dataset_id": dataset_id, "sample_size": 4, "seed": 1, "method": "all"},
        )
        assert response.status_code == 200, response.text
        selection = response.json()
        test_client.app.state.gate_selection = selection
        test_client.app.state.gate_dataset_id = dataset_id
        yield test_client


def write_run(client, verdicts, *, status="completed"):
    """Write the checkpoint and stage artifacts that a finished worker leaves behind."""
    state = client.app.state
    selection = state.gate_selection
    data_dir = state.runtimes.current.config.app.data_dir
    checkpoints = Checkpoints(data_dir / "api-runs")
    saved = json.loads((data_dir / "datasets" / f"{selection['selection_id']}.json").read_bytes())
    pair_ids = saved["pair_ids"]
    summary = RunSummary(
        run_id=RUN_ID,
        selection_id=selection["selection_id"],
        mode=MODE,
        status=status,
        started_at=datetime.now(UTC),
        dataset_id=state.gate_dataset_id,
        total_pairs=len(pair_ids),
        processing_size=2,
        policy_version=None,
    )
    request = RunRequest(
        run_id=RUN_ID, selection_id=selection["selection_id"], mode=MODE, processing_size=2, auto_repair=False
    )
    checkpoint = RunCheckpoint(
        request=request,
        summary=summary,
        dataset_id=state.gate_dataset_id,
        source=data_dir / "datasets" / f"{state.gate_dataset_id}.parquet",
        pair_ids=pair_ids,
    )
    checkpoints.root.mkdir(parents=True, exist_ok=True)
    checkpoints.save(checkpoint)
    directory = checkpoints.root / MODE / RUN_ID
    directory.mkdir(parents=True, exist_ok=True)
    policy_bytes = json.dumps({"policy_version": "t-v1"}).encode()
    (directory / "translation-policy.json").write_bytes(policy_bytes)
    policy_sha256 = hashlib.sha256(policy_bytes).hexdigest()
    translation_fields = set(TranslatedPair.model_fields)
    rows = [TranslatedPair(**item.model_dump(include=translation_fields)) for item in verdicts]
    (directory / "translations.jsonl").write_text(
        "".join(item.model_dump_json(exclude_none=True) + "\n" for item in rows), encoding="utf-8"
    )
    (directory / "validation-policy.json").write_text(
        json.dumps({"policy_version": "val-v1", "translation_policy_sha256": policy_sha256}), encoding="utf-8"
    )
    (directory / "validations.jsonl").write_text(
        "".join(item.model_dump_json(exclude_none=True) + "\n" for item in verdicts), encoding="utf-8"
    )
    return checkpoint


def make_verdicts(client, *, pending=()):
    """Build passing verdicts from the curated pairs of the confirmed selection."""
    state = client.app.state
    selection = state.gate_selection
    _, pairs = state.datasets.load_selection_pairs(selection["selection_id"])
    verdicts = []
    for pair in pairs:
        translated = TranslatedPair(
            **pair.model_dump(),
            run_id=RUN_ID,
            batch_id=selection["selection_id"],
            question_vietnamese=f"Câu hỏi {pair.pair_id}?",
            answer_vietnamese=f"Trả lời {pair.pair_id}.",
            attempt=1,
        )
        is_pending = pair.pair_id in pending
        verdicts.append(
            PairVerdict(
                **translated.model_dump(),
                policy_version="val-v1",
                rule_flags=[],
                judges_skipped=False,
                judge_votes=[],
                route=VerdictRoute.HUMAN if is_pending else VerdictRoute.PASS,
                status=VerdictStatus.PENDING if is_pending else VerdictStatus.PASS,
            )
        )
    return verdicts


def test_gate_route_runs_and_lists_reports_newest_first(client):
    write_run(client, make_verdicts(client))

    response = client.post(f"{URL}/{RUN_ID}/gate", json={})
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["status"] == "ready_for_audit"
    assert report["run_id"] == RUN_ID
    assert [result["gate_id"] for result in report["results"]] == [
        "one_result_per_pair",
        "same_english_source",
        "checked_text_unchanged",
        "no_incorrect_merges",
        "error_rate_group_1",
        "error_rate_group_2",
    ]
    assert all(result["passed"] is True for result in report["results"][:4])
    # Without a database no audit sample is drawn; the reason names the missing URL.
    for result in report["results"][4:]:
        assert result["passed"] is None
        assert "REVIEW_DATABASE_URL" in (result["reason"] or "")

    second = client.post(f"{URL}/{RUN_ID}/gate", json={})
    assert second.status_code == 200
    reports = client.get(f"{URL}/{RUN_ID}/gates").json()
    assert [item["gate_run_id"] for item in reports] == [second.json()["gate_run_id"], report["gate_run_id"]]


def test_gate_reports_are_empty_before_the_first_gate(client):
    write_run(client, make_verdicts(client))

    response = client.get(f"{URL}/{RUN_ID}/gates")

    assert response.status_code == 200
    assert response.json() == []


def test_unknown_run_returns_404_without_a_lock_file(client):
    response = client.post(f"{URL}/missing/gate", json={})
    assert response.status_code == 404
    data_dir = client.app.state.runtimes.current.config.app.data_dir
    assert not (data_dir / "api-runs" / "missing.lock").exists()
    missing_reports = client.get(f"{URL}/missing/gates")
    assert missing_reports.status_code == 404
    assert missing_reports.json() == {"detail": "Unknown run"}


def test_active_lock_returns_409_and_writes_no_report(client):
    write_run(client, make_verdicts(client))
    checkpoints = Checkpoints(client.app.state.runtimes.current.config.app.data_dir / "api-runs")
    lock = checkpoints.acquire(RUN_ID)
    try:
        response = client.post(f"{URL}/{RUN_ID}/gate", json={})
        assert response.status_code == 409
        assert not (checkpoints.root / MODE / RUN_ID / "gate-reports").exists()
    finally:
        lock.close()


def test_crashed_worker_checkpoint_still_marked_running_can_be_gated(client):
    checkpoint = write_run(client, make_verdicts(client), status="running")
    assert checkpoint.summary.status == "running"

    response = client.post(f"{URL}/{RUN_ID}/gate", json={})

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ready_for_audit"


def test_form_post_is_rejected(client):
    write_run(client, make_verdicts(client))
    response = client.post(f"{URL}/{RUN_ID}/gate", headers={"Origin": "https://example.org"})
    assert response.status_code == 415


def test_blocked_report_lists_the_offending_pairs(client):
    write_run(client, make_verdicts(client, pending=("p2",)))

    response = client.post(f"{URL}/{RUN_ID}/gate", json={})

    assert response.status_code == 200
    report = response.json()
    assert report["status"] == "blocked"
    assert [result["gate_id"] for result in report["results"]] == [
        "one_result_per_pair",
        "same_english_source",
        "checked_text_unchanged",
        "no_incorrect_merges",
        "error_rate_group_1",
        "error_rate_group_2",
    ]
    first = report["results"][0]
    assert first["gate_id"] == "one_result_per_pair"
    assert first["passed"] is False
    assert first["findings"][0]["pair_id"] == "p2"
    assert all(result["passed"] is None for result in report["results"][1:])


def test_database_error_returns_503(client):
    write_run(client, make_verdicts(client))

    class FailingReviews:
        def load_decisions(self, run_id: str):
            raise psycopg.OperationalError("database unavailable")

    client.app.state.batch_gate._reviews = FailingReviews()
    response = client.post(f"{URL}/{RUN_ID}/gate", json={})

    assert response.status_code == 503


def test_review_decisions_unblock_the_gate(review_database, client):
    """A pending pair blocks one_result_per_pair; a human rejection makes the batch ready for audit."""
    checkpoint = write_run(client, make_verdicts(client, pending=("p2",)))
    reviews = client.app.state.reviews
    assert reviews is not None
    summary = checkpoint.summary
    verdicts = make_verdicts(client, pending=("p2",))
    reviews.enqueue(summary, [item for item in verdicts if item.pair_id == "p2"])

    blocked = client.post(f"{URL}/{RUN_ID}/gate", json={}).json()
    assert blocked["status"] == "blocked"

    page = client.get("/api/v1/validation/reviews", params={"run_id": RUN_ID}).json()
    item = page["items"][0]
    response = client.patch(
        f"/api/v1/validation/reviews/{item['review_id']}",
        json={"action": "reject", "reviewer": "tester", "note": "Wrong answer"},
    )
    assert response.status_code == 200, response.text

    report = client.post(f"{URL}/{RUN_ID}/gate", json={}).json()
    assert report["status"] == "ready_for_audit"
    assert report["counts_by_status"] == {"pass": 3, "rejected": 1}


def test_delete_dataset_names_run_with_gate_reports(client):
    """A 409 from DELETE names the run and notes its batch gate reports."""
    write_run(client, make_verdicts(client))
    response = client.post(f"{URL}/{RUN_ID}/gate", json={})
    assert response.status_code == 200

    dataset_id = client.app.state.gate_dataset_id
    response = client.delete(f"/api/v1/datasets/{dataset_id}")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert RUN_ID in detail
    assert "(has batch gate reports)" in detail
