"""Integration tests for the blind audit HTTP API and the gate wiring, through the real app."""

import base64
import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime
from uuid import uuid4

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

RUNS_URL = "/api/v1/runs"
AUDITS_URL = "/api/v1/audits"
MODE = "dry_run"
PAIR_IDS = ["pair-alpha-1", "pair-alpha-2", "pair-alpha-3", "pair-alpha-4"]
IMAGE_IDS = ["img-beta-1", "img-beta-2", "img-beta-3", "img-beta-4"]
QUESTION_ENGLISH = "What disease affects this leaf?"
ANSWER_ENGLISH = "Red leaf spot."
QUESTION_VIETNAMESE = "Bệnh nào hại chiếc lá này?"
ANSWER_VIETNAMESE = "Đốm lá đỏ."
COLUMNS = (
    "qa_id, image_id, split_group_id, split, question_category, question, answer, answer_type,"
    " crop, disease, category, severity"
)
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
# With 4 pairs in group 1 and a sample of 2, zero errors bound at 0.5 and one error at 0.75.
CEILING = 0.6


def write_source(path) -> None:
    columns = ", ".join(f"{name} VARCHAR" for name in COLUMNS.split(", "))
    rows = [
        (
            pair_id,
            image_id,
            f"grp-{pair_id}",
            "validation",
            "diagnosis",
            QUESTION_ENGLISH,
            ANSWER_ENGLISH,
            None,
            "tea",
            "rust",
            "disease",
            "mild",
        )
        for pair_id, image_id in zip(PAIR_IDS, IMAGE_IDS, strict=True)
    ]
    with duckdb.connect() as connection:
        connection.execute(f"CREATE TABLE pairs ({columns})")
        connection.executemany("INSERT INTO pairs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        connection.execute(f"COPY pairs TO '{path}' (FORMAT PARQUET)")


@pytest.fixture
def client(tmp_path, monkeypatch, review_database):
    """Start the real app with a small audit section and an isolated review database."""
    images_root = tmp_path / "images"
    images_root.mkdir()
    for image_id in IMAGE_IDS:
        (images_root / image_id).write_bytes(PNG_BYTES)
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(
        f"""
app: {{data_dir: {tmp_path / "data"}}}
validation:
  policy_version: val-v1
  judge_roles: [judge_a]
  judge_prompt: Judge.
  images_root: {images_root}
audit:
  confidence: 0.95
  group_1: {{ceiling: {CEILING}, sample_size: 2}}
  group_2: {{ceiling: {CEILING}, sample_size: 2}}
  double_graded_share: 0.5
  max_samples: 2
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(app_config.pipeline, "config_path", config_path)
    with TestClient(app) as test_client:
        source = tmp_path / "source.parquet"
        write_source(source)
        response = test_client.post(
            "/api/v1/datasets/import?name=audit",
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
        test_client.app.state.audit_selection = response.json()
        test_client.app.state.audit_dataset_id = dataset_id
        yield test_client


def make_verdicts(client, run_id):
    """Build passing attempt-1 verdicts with generic texts, so no text names a pair or image."""
    state = client.app.state
    selection = state.audit_selection
    _, pairs = state.datasets.load_selection_pairs(selection["selection_id"])
    verdicts = []
    for pair in pairs:
        translated = TranslatedPair(
            **pair.model_dump(),
            run_id=run_id,
            batch_id=selection["selection_id"],
            question_vietnamese=QUESTION_VIETNAMESE,
            answer_vietnamese=ANSWER_VIETNAMESE,
            attempt=1,
        )
        verdicts.append(
            PairVerdict(
                **translated.model_dump(),
                policy_version="val-v1",
                rule_flags=[],
                judges_skipped=False,
                judge_votes=[],
                route=VerdictRoute.PASS,
                status=VerdictStatus.PASS,
            )
        )
    return verdicts


def write_run(client, run_id, verdicts) -> None:
    """Write the checkpoint and stage artifacts that a finished worker leaves behind."""
    state = client.app.state
    selection = state.audit_selection
    data_dir = state.runtimes.current.config.app.data_dir
    checkpoints = Checkpoints(data_dir / "api-runs")
    saved = json.loads((data_dir / "datasets" / f"{selection['selection_id']}.json").read_bytes())
    pair_ids = saved["pair_ids"]
    summary = RunSummary(
        run_id=run_id,
        selection_id=selection["selection_id"],
        mode=MODE,
        status="completed",
        started_at=datetime.now(UTC),
        dataset_id=state.audit_dataset_id,
        total_pairs=len(pair_ids),
        processing_size=2,
        policy_version=None,
    )
    request = RunRequest(
        run_id=run_id, selection_id=selection["selection_id"], mode=MODE, processing_size=2, auto_repair=False
    )
    checkpoint = RunCheckpoint(
        request=request,
        summary=summary,
        dataset_id=state.audit_dataset_id,
        source=data_dir / "datasets" / f"{state.audit_dataset_id}.parquet",
        pair_ids=pair_ids,
    )
    checkpoints.root.mkdir(parents=True, exist_ok=True)
    checkpoints.save(checkpoint)
    directory = checkpoints.root / MODE / run_id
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


def grade_all(client, run_id, *, error_items=0):
    """Grade every open item over HTTP, one fresh grader per item. Return the final progress."""
    graded = 0
    while True:
        grader = f"grader-{graded}"
        assignment = client.get(f"{AUDITS_URL}/{run_id}/next", params={"grader": grader}).json()
        item = assignment["item"]
        if item is None:
            return assignment["progress"]
        has_error = graded < error_items
        response = client.post(
            f"{AUDITS_URL}/items/{item['item_id']}/grade",
            json={"grader": grader, "has_error": has_error, "note": "Wrong disease" if has_error else None},
        )
        assert response.status_code == 200, response.text
        graded += 1
        progress = response.json()
        if progress["graded"] == progress["total"]:
            return progress


def query_items(review_database, run_id):
    with psycopg.connect(review_database) as connection:
        return connection.execute(
            "SELECT item_id, pair_id, grader_key FROM audit_items WHERE run_id = %s ORDER BY item_id", (run_id,)
        ).fetchall()


def add_review_decision(review_database, pair_id, reviewer) -> None:
    """Save a review decision on a pair in another run, directly in the review queue."""
    with psycopg.connect(review_database) as connection:
        connection.execute(
            """
            INSERT INTO review_queue
                (review_id, run_id, attempt, kind, target_ids, priority, created_at,
                 label, reviewer, labeled_at, evidence)
            VALUES (%s, %s, 1, 'qa_validation', %s, 'P2', now(), 'accepted', %s, now(), '{}'::jsonb)
            """,
            (uuid4(), "review-run", [pair_id], reviewer),
        )


def run_gate(client, run_id):
    response = client.post(f"{RUNS_URL}/{run_id}/gate", json={})
    assert response.status_code == 200, response.text
    return response.json()


def test_grader_facing_responses_are_blind(client):
    """AC 1: exact key sets, and no pair ID or image ID in any grader-facing body or header."""
    write_run(client, "run-blind", make_verdicts(client, "run-blind"))
    assert run_gate(client, "run-blind")["status"] == "ready_for_audit"

    responses = []
    listing = client.get(AUDITS_URL)
    assert listing.status_code == 200, listing.text
    responses.append(listing)
    assert [audit["run_id"] for audit in listing.json()] == ["run-blind"]
    for audit in listing.json():
        assert set(audit) == {"run_id", "batch_id", "mode", "created_at", "progress"}
        assert set(audit["progress"]) == {"graded", "total"}

    assignment = client.get(f"{AUDITS_URL}/run-blind/next", params={"grader": "alice"})
    assert assignment.status_code == 200, assignment.text
    responses.append(assignment)
    body = assignment.json()
    assert set(body) == {"item", "progress", "waiting_for_others"}
    assert set(body["progress"]) == {"graded", "total"}
    assert set(body["item"]) == {
        "item_id",
        "question_english",
        "answer_english",
        "question_vietnamese",
        "answer_vietnamese",
    }

    grade = client.post(
        f"{AUDITS_URL}/items/{body['item']['item_id']}/grade",
        json={"grader": "alice", "has_error": False, "note": None},
    )
    assert grade.status_code == 200, grade.text
    responses.append(grade)
    assert set(grade.json()) == {"graded", "total"}

    image = client.get(f"{AUDITS_URL}/items/{body['item']['item_id']}/image")
    assert image.status_code == 200, image.text
    assert image.content == PNG_BYTES
    assert image.headers["content-type"] == "image/png"
    assert image.headers["x-content-type-options"] == "nosniff"

    for response in responses:
        for secret in (*PAIR_IDS, *IMAGE_IDS):
            assert secret not in response.text
            for value in response.headers.values():
                assert secret not in value
    for value in image.headers.values():
        for secret in (*PAIR_IDS, *IMAGE_IDS):
            assert secret not in value


def test_reviewer_never_gets_the_pair_and_gets_409_when_saving_it_directly(client, review_database):
    """AC 2: a reviewer of a pair is never offered it, and a direct save conflicts."""
    for pair_id in PAIR_IDS:
        add_review_decision(review_database, pair_id, reviewer="carol")
    write_run(client, "run-ac2", make_verdicts(client, "run-ac2"))
    assert run_gate(client, "run-ac2")["status"] == "ready_for_audit"

    assignment = client.get(f"{AUDITS_URL}/run-ac2/next", params={"grader": "carol"}).json()
    assert assignment["item"] is None
    assert assignment["waiting_for_others"] == assignment["progress"]["total"]

    items = query_items(review_database, "run-ac2")
    assert items
    response = client.post(
        f"{AUDITS_URL}/items/{items[0][0]}/grade", json={"grader": "carol", "has_error": False, "note": None}
    )
    assert response.status_code == 409

    # Another grader can still take the items.
    other = client.get(f"{AUDITS_URL}/run-ac2/next", params={"grader": "dave"}).json()
    assert other["item"] is not None


def test_same_grader_gets_409_on_the_second_grade_of_a_pair(client, review_database):
    """AC 2: one grader cannot grade both items of a double-graded pair; grades are final."""
    write_run(client, "run-ac2b", make_verdicts(client, "run-ac2b"))
    assert run_gate(client, "run-ac2b")["status"] == "ready_for_audit"

    items = query_items(review_database, "run-ac2b")
    counts = Counter(pair_id for _, pair_id, _ in items)
    double_pair = next(pair_id for pair_id, count in counts.items() if count == 2)
    first, second = [item_id for item_id, pair_id, _ in items if pair_id == double_pair]

    response = client.post(
        f"{AUDITS_URL}/items/{first}/grade", json={"grader": "alice", "has_error": False, "note": None}
    )
    assert response.status_code == 200
    # An identical resend succeeds again.
    response = client.post(
        f"{AUDITS_URL}/items/{first}/grade", json={"grader": "alice", "has_error": False, "note": None}
    )
    assert response.status_code == 200
    # The same grader key cannot grade the second item of the pair.
    response = client.post(
        f"{AUDITS_URL}/items/{second}/grade", json={"grader": " ALICE ", "has_error": False, "note": None}
    )
    assert response.status_code == 409
    # A different grader can.
    response = client.post(
        f"{AUDITS_URL}/items/{second}/grade", json={"grader": "bob", "has_error": False, "note": None}
    )
    assert response.status_code == 200
    # Any different second grade on the first item conflicts.
    response = client.post(
        f"{AUDITS_URL}/items/{first}/grade", json={"grader": "alice", "has_error": True, "note": None}
    )
    assert response.status_code == 409

    # The message never says whether the other grade differs: another person's identical and
    # different grades get the same message, and it does not contain the word "different".
    messages = []
    for grade in (
        {"grader": "bob", "has_error": False, "note": None},
        {"grader": "bob", "has_error": True, "note": "Another note"},
    ):
        response = client.post(f"{AUDITS_URL}/items/{first}/grade", json=grade)
        assert response.status_code == 409
        messages.append(response.json()["detail"])
    assert messages[0] == messages[1]
    assert "different" not in messages[0].lower()


def test_audit_flow_over_http(client):
    """AC 3 to 5: gate ready_for_audit, grade all over HTTP, gate passed, reports listed."""
    write_run(client, "run-flow", make_verdicts(client, "run-flow"))

    first = run_gate(client, "run-flow")
    assert first["status"] == "ready_for_audit"
    assert all(result["passed"] is None for result in first["results"][4:])

    listing = client.get(AUDITS_URL).json()
    assert [audit["run_id"] for audit in listing] == ["run-flow"]
    assert listing[0]["progress"] == {"graded": 0, "total": 3}

    progress = grade_all(client, "run-flow")
    assert progress == {"graded": 3, "total": 3}

    second = run_gate(client, "run-flow")
    assert second["status"] == "passed"
    group_1, group_2 = second["results"][4], second["results"][5]
    assert group_1["gate_id"] == "error_rate_group_1"
    assert group_1["passed"] is True
    assert group_1["numerator"] == 0
    assert group_1["denominator"] == 2
    assert group_1["upper_bound"] == pytest.approx(0.5)
    assert group_1["ceiling"] == CEILING
    assert group_2["gate_id"] == "error_rate_group_2"
    assert group_2["passed"] is True
    assert group_2["numerator"] == 0
    assert group_2["denominator"] == 0
    assert group_2["upper_bound"] is None
    assert second["agreement"]["double_graded"] == 1
    assert second["agreement"]["raw_agreement"] == 1.0
    assert second["agreement"]["kappa"] is None

    reports = client.get(f"{RUNS_URL}/run-flow/gates").json()
    assert [report["status"] for report in reports] == ["passed", "ready_for_audit"]
    assert all(len(report["results"]) == 6 for report in reports)


def test_audit_flow_with_errors_blocks(client):
    """AC 3 to 5: error grades block the gate, with the bound and the ceiling in the report."""
    write_run(client, "run-errors", make_verdicts(client, "run-errors"))
    assert run_gate(client, "run-errors")["status"] == "ready_for_audit"

    progress = grade_all(client, "run-errors", error_items=1)
    assert progress == {"graded": 3, "total": 3}

    report = run_gate(client, "run-errors")
    assert report["status"] == "blocked"
    group_1 = report["results"][4]
    assert group_1["passed"] is False
    assert group_1["numerator"] == 1
    assert group_1["denominator"] == 2
    assert group_1["upper_bound"] == pytest.approx(0.75)
    assert group_1["ceiling"] == CEILING
    finding = group_1["findings"][0]
    assert finding["pair_id"] in PAIR_IDS
    assert "Wrong disease" in finding["reason"]
    assert "grader" not in finding["reason"]


def test_incomplete_sample_stays_ready_for_audit_without_an_error_count(client):
    """AC 3 to 5: open grades keep the gate ready_for_audit and never show an error count."""
    write_run(client, "run-partial", make_verdicts(client, "run-partial"))
    assert run_gate(client, "run-partial")["status"] == "ready_for_audit"

    # Save two grades, one of them an error grade.
    for index in range(2):
        assignment = client.get(f"{AUDITS_URL}/run-partial/next", params={"grader": f"grader-{index}"}).json()
        response = client.post(
            f"{AUDITS_URL}/items/{assignment['item']['item_id']}/grade",
            json={"grader": f"grader-{index}", "has_error": index == 0, "note": None},
        )
        assert response.status_code == 200, response.text

    report = run_gate(client, "run-partial")
    assert report["status"] == "ready_for_audit"
    for result in report["results"][4:]:
        assert result["passed"] is None
        assert result["numerator"] is None
        assert result["denominator"] is None
        assert result["upper_bound"] is None
        assert result["ceiling"] == CEILING
        # The reason gives the saved and required grades, never the saved error count (1).
        assert set(re.findall(r"\d+", result["reason"] or "")) == {"2", "3"}


def test_gate_report_separates_notes_from_findings(client, review_database):
    """A No-error note lands in notes with pair_id and group_id; an error note stays in findings."""
    write_run(client, "run-notes", make_verdicts(client, "run-notes"))
    assert run_gate(client, "run-notes")["status"] == "ready_for_audit"
    items = query_items(review_database, "run-notes")
    counts = Counter(pair_id for _, pair_id, _ in items)
    double_pair = next(pair_id for pair_id, count in counts.items() if count == 2)
    single_pair = next(pair_id for pair_id, count in counts.items() if count == 1)
    double_items = [str(item_id) for item_id, pair_id, _ in items if pair_id == double_pair]
    single_item = next(str(item_id) for item_id, pair_id, _ in items if pair_id == single_pair)

    # A note on a pair without an error, and an error grade with a note on the other pair.
    response = client.post(
        f"{AUDITS_URL}/items/{single_item}/grade",
        json={"grader": "alice", "has_error": False, "note": "The image does not match."},
    )
    assert response.status_code == 200, response.text
    response = client.post(
        f"{AUDITS_URL}/items/{double_items[0]}/grade",
        json={"grader": "bob", "has_error": True, "note": "Wrong disease."},
    )
    assert response.status_code == 200, response.text

    # Before the last grade, the report has no notes and no error count, but the ceilings.
    report = run_gate(client, "run-notes")
    assert report["status"] == "ready_for_audit"
    for result in report["results"][4:]:
        assert result["notes"] == []
        assert result["findings"] == []
        assert result["upper_bound"] is None
        assert result["ceiling"] == CEILING

    # The last grade completes the sample.
    response = client.post(
        f"{AUDITS_URL}/items/{double_items[1]}/grade",
        json={"grader": "carol", "has_error": True, "note": None},
    )
    assert response.status_code == 200, response.text

    report = run_gate(client, "run-notes")
    group_1, group_2 = report["results"][4:]
    # The error pair and its note stay in findings only.
    assert [finding["pair_id"] for finding in group_1["findings"]] == [double_pair]
    assert "Wrong disease." in group_1["findings"][0]["reason"]
    # The No-error note lands in notes of the correct group, with pair_id and group_id.
    assert group_1["notes"] == [
        {"pair_id": single_pair, "group_id": f"grp-{single_pair}", "reason": "The image does not match."}
    ]
    # The note changed neither the numerator nor the conclusion: only the error pair counts.
    assert group_1["numerator"] == 1
    assert group_1["passed"] is False
    assert group_2["notes"] == []
    assert group_2["findings"] == []


def test_sample_limit_blocks_a_further_run(client, review_database):
    write_run(client, "run-limit-a", make_verdicts(client, "run-limit-a"))
    write_run(client, "run-limit-b", make_verdicts(client, "run-limit-b"))
    for run_id in ("run-limit-a", "run-limit-b"):
        assert run_gate(client, run_id)["status"] == "ready_for_audit"
        assignment = client.get(f"{AUDITS_URL}/{run_id}/next", params={"grader": "alice"}).json()
        response = client.post(
            f"{AUDITS_URL}/items/{assignment['item']['item_id']}/grade",
            json={"grader": "alice", "has_error": False, "note": None},
        )
        assert response.status_code == 200, response.text

    write_run(client, "run-limit-c", make_verdicts(client, "run-limit-c"))
    report = run_gate(client, "run-limit-c")

    assert report["status"] == "blocked"
    for result in report["results"][4:]:
        assert result["passed"] is False
        assert "2" in re.findall(r"\d+", result["reason"] or "")
    with psycopg.connect(review_database) as connection:
        count = connection.execute("SELECT count(*) FROM audit_samples WHERE run_id = %s", ("run-limit-c",)).fetchone()[
            0
        ]
    assert count == 0


def test_changed_text_after_the_draw_is_blocked(client):
    verdicts = make_verdicts(client, "run-text")
    write_run(client, "run-text", verdicts)
    assert run_gate(client, "run-text")["status"] == "ready_for_audit"

    # Change one Vietnamese answer in both stage artifacts, keeping them consistent.
    changed = [
        verdict.model_copy(update={"answer_vietnamese": "Đáp án khác."}) if verdict.pair_id == PAIR_IDS[0] else verdict
        for verdict in verdicts
    ]
    write_run(client, "run-text", changed)

    report = run_gate(client, "run-text")
    assert report["status"] == "blocked"
    assert all(result["passed"] is True for result in report["results"][:4])
    for result in report["results"][4:]:
        assert result["passed"] is False
        assert "new run" in (result["reason"] or "").lower()


def test_unknown_ids_return_404(client):
    assert client.get(f"{AUDITS_URL}/unknown-run/next", params={"grader": "alice"}).status_code == 404
    unknown_item = uuid4()
    response = client.post(
        f"{AUDITS_URL}/items/{unknown_item}/grade", json={"grader": "alice", "has_error": False, "note": None}
    )
    assert response.status_code == 404
    assert client.get(f"{AUDITS_URL}/items/{unknown_item}/image").status_code == 404


def test_invalid_grader_and_grade_bodies_return_422(client):
    write_run(client, "run-422", make_verdicts(client, "run-422"))
    assert run_gate(client, "run-422")["status"] == "ready_for_audit"
    assignment = client.get(f"{AUDITS_URL}/run-422/next", params={"grader": "alice"}).json()
    item_id = assignment["item"]["item_id"]

    assert client.get(f"{AUDITS_URL}/run-422/next").status_code == 422
    assert client.get(f"{AUDITS_URL}/run-422/next", params={"grader": "   "}).status_code == 422
    assert client.get(f"{AUDITS_URL}/run-422/next", params={"grader": "x" * 101}).status_code == 422
    response = client.post(f"{AUDITS_URL}/items/{item_id}/grade", json={"grader": "alice", "has_error": "yes"})
    assert response.status_code == 422
    response = client.post(f"{AUDITS_URL}/items/{item_id}/grade", json={"grader": "   ", "has_error": False})
    assert response.status_code == 422
    response = client.post(
        f"{AUDITS_URL}/items/{item_id}/grade",
        json={"grader": "alice", "has_error": False, "pair_id": PAIR_IDS[0]},
    )
    assert response.status_code == 422


def test_audit_routes_return_503_without_a_database(tmp_path, monkeypatch):
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(f"app: {{data_dir: {tmp_path / 'data'}}}\n", encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", config_path)
    with TestClient(app) as test_client:
        assert test_client.get(AUDITS_URL).status_code == 503
        assert test_client.get(f"{AUDITS_URL}/run-x/next", params={"grader": "alice"}).status_code == 503
        response = test_client.post(
            f"{AUDITS_URL}/items/{uuid4()}/grade", json={"grader": "alice", "has_error": False, "note": None}
        )
        assert response.status_code == 503
        assert test_client.get(f"{AUDITS_URL}/items/{uuid4()}/image").status_code == 503


def test_skip_leaves_items_out_of_the_offer(client, review_database):
    write_run(client, "run-skip", make_verdicts(client, "run-skip"))
    assert run_gate(client, "run-skip")["status"] == "ready_for_audit"
    items = query_items(review_database, "run-skip")
    assert len(items) == 3
    item_ids = [str(item_id) for item_id, _, _ in items]

    first = client.get(f"{AUDITS_URL}/run-skip/next", params={"grader": "alice"}).json()
    offered = first["item"]["item_id"]
    assert first["waiting_for_others"] is None

    # A skipped item is not offered again.
    skipped = client.get(f"{AUDITS_URL}/run-skip/next", params=[("grader", "alice"), ("skip", offered)]).json()
    assert skipped["item"] is not None
    assert skipped["item"]["item_id"] != offered

    # Skipping every item the grader could take leaves no offer and counts nothing as waiting.
    params = [("grader", "alice"), *[("skip", item_id) for item_id in item_ids]]
    none = client.get(f"{AUDITS_URL}/run-skip/next", params=params).json()
    assert none["item"] is None
    assert none["waiting_for_others"] == 0
    assert none["progress"] == {"graded": 0, "total": 3}


def test_skip_keeps_counting_items_the_grader_cannot_take(client, review_database):
    write_run(client, "run-skip2", make_verdicts(client, "run-skip2"))
    assert run_gate(client, "run-skip2")["status"] == "ready_for_audit"
    items = query_items(review_database, "run-skip2")
    counts = Counter(pair_id for _, pair_id, _ in items)
    double_pair = next(pair_id for pair_id, count in counts.items() if count == 2)
    single = next(item_id for item_id, pair_id, _ in items if pair_id != double_pair)
    # Carol reviewed the double-graded pair in another run, so she cannot take its two items.
    add_review_decision(review_database, double_pair, reviewer="carol")

    offered = client.get(f"{AUDITS_URL}/run-skip2/next", params={"grader": "carol"}).json()
    assert offered["item"]["item_id"] == str(single)
    assert offered["waiting_for_others"] is None

    # Skipping the one item she could take leaves no offer; the two she cannot take still count.
    skipped = client.get(f"{AUDITS_URL}/run-skip2/next", params=[("grader", "carol"), ("skip", str(single))]).json()
    assert skipped["item"] is None
    assert skipped["waiting_for_others"] == 2


def test_invalid_skip_values_return_422(client):
    write_run(client, "run-skip3", make_verdicts(client, "run-skip3"))
    assert run_gate(client, "run-skip3")["status"] == "ready_for_audit"
    response = client.get(f"{AUDITS_URL}/run-skip3/next", params=[("grader", "alice"), ("skip", "not-a-uuid")])
    assert response.status_code == 422
    params = [("grader", "alice"), *[("skip", str(uuid4())) for _ in range(601)]]
    assert client.get(f"{AUDITS_URL}/run-skip3/next", params=params).status_code == 422


def test_skip_hides_the_whole_pair(client, review_database):
    """Contract: assign leaves the pairs of the skipped items out of the offer."""
    write_run(client, "run-skip4", make_verdicts(client, "run-skip4"))
    assert run_gate(client, "run-skip4")["status"] == "ready_for_audit"
    items = query_items(review_database, "run-skip4")
    counts = Counter(pair_id for _, pair_id, _ in items)
    double_pair = next(pair_id for pair_id, count in counts.items() if count == 2)
    single_pair = next(pair_id for pair_id, count in counts.items() if count == 1)
    double_item = next(str(item_id) for item_id, pair_id, _ in items if pair_id == double_pair)
    single_item = next(str(item_id) for item_id, pair_id, _ in items if pair_id == single_pair)

    # Skip one item of each pair: both pairs leave the offer, so nothing is offered.
    params = [("grader", "alice"), ("skip", double_item), ("skip", single_item)]
    assignment = client.get(f"{AUDITS_URL}/run-skip4/next", params=params).json()
    assert assignment["item"] is None
    assert assignment["waiting_for_others"] == 0


def test_skip_of_one_item_hides_both_items_of_a_double_graded_pair(client, review_database):
    """Contract: a skip hides both items of a pair with two grades, so the second grade stays hidden."""
    write_run(client, "run-skip5", make_verdicts(client, "run-skip5"))
    assert run_gate(client, "run-skip5")["status"] == "ready_for_audit"
    items = query_items(review_database, "run-skip5")
    counts = Counter(pair_id for _, pair_id, _ in items)
    double_pair = next(pair_id for pair_id, count in counts.items() if count == 2)
    single_pair = next(pair_id for pair_id, count in counts.items() if count == 1)
    double_item = next(str(item_id) for item_id, pair_id, _ in items if pair_id == double_pair)
    single_item = next(str(item_id) for item_id, pair_id, _ in items if pair_id == single_pair)

    # Skip one item of the double-graded pair only. Its other item stays hidden, so the
    # one item of the single-graded pair is the only offer left.
    params = [("grader", "alice"), ("skip", double_item)]
    assignment = client.get(f"{AUDITS_URL}/run-skip5/next", params=params).json()
    assert assignment["item"] is not None
    assert assignment["item"]["item_id"] == single_item
    assert assignment["progress"] == {"graded": 0, "total": 3}

    # Repeating the same skip never offers the pair's other item either.
    repeated = client.get(f"{AUDITS_URL}/run-skip5/next", params=params).json()
    assert repeated["item"] is not None
    assert repeated["item"]["item_id"] == single_item
