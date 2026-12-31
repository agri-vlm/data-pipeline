"""Integration tests for Human Review v2 through the real FastAPI app lifespan."""

import base64
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import UUID

import duckdb
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from starlette.staticfiles import StaticFiles
from test_console_e2e import serve

import src.main as main_module
from src.app_config import PipelineConfig
from src.reviews.store import ReviewRepository

RUNS_URL = "/api/v1/runs"
REVIEWS_URL = "/api/v1/validation/reviews"

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _write_parquet(path, questions):
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE pairs (qa_id VARCHAR, question VARCHAR)")
        connection.executemany("INSERT INTO pairs VALUES (?, ?)", [(key, text) for text, key in questions.items()])
        connection.sql("""
            SELECT qa_id, replace(qa_id, 'pair_', 'img_') || '.png' AS image_id,
                   'leaf' AS split_group_id, 'val' AS split, 'diagnosis' AS question_category,
                   question, 'Red leaf spot' AS answer, 'tea' AS crop,
                   'red leaf spot' AS disease, 'disease' AS category, 'UNKNOWN' AS severity
            FROM pairs
        """).write_parquet(str(path))


def _import_and_select(client: TestClient, parquet_path, sample_size: int) -> str:
    imported = client.post(
        "/api/v1/datasets/import",
        content=parquet_path.read_bytes(),
        headers={"content-type": "application/octet-stream"},
    )
    assert imported.status_code == 200, imported.text
    dataset_id = imported.json()["dataset_id"]
    selected = client.post(
        "/api/v1/selections",
        json={"dataset_id": dataset_id, "sample_size": sample_size, "seed": 1, "method": "all"},
    )
    assert selected.status_code == 200, selected.text
    return selected.json()["selection_id"]


def _wait_for_run(client: TestClient, run_id: str) -> dict:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        summary = client.get(f"{RUNS_URL}/{run_id}").json()
        if summary["status"] != "running":
            return summary
        time.sleep(0.01)
    pytest.fail(f"Run {run_id!r} did not finish")


def _start_run(
    client: TestClient, run_id: str, selection_id: str, *, processing_size: int = 4, auto_repair: bool = True
):
    response = client.post(
        RUNS_URL,
        json={
            "run_id": run_id,
            "selection_id": selection_id,
            "mode": "dry_run",
            "processing_size": processing_size,
            "auto_repair": auto_repair,
        },
    )
    assert response.status_code == 200, response.text
    return _wait_for_run(client, run_id)


@pytest.fixture
def review_env(tmp_path, monkeypatch, review_database):
    """Wire the real FastAPI app to an offline FunctionModel and isolated review_database."""
    images_root = tmp_path / "images"
    images_root.mkdir()
    for name in ("img_pass.png", "img_p0.png", "img_p1.png", "img_p2.png"):
        (images_root / name).write_bytes(PNG_BYTES)

    glossary = tmp_path / "terms.csv"
    glossary.write_text("source,target\ntea,chè\nred leaf spot,đốm lá đỏ\n", encoding="utf-8")

    parquet_path = tmp_path / "input.parquet"
    questions = {
        "What disease affects this tea?": "pair_pass",
        "What disease is on the tea leaf?": "pair_p0",
        "What disease is this tea showing?": "pair_p1",
        "Which disease affects the tea plant?": "pair_p2",
    }
    _write_parquet(parquet_path, questions)

    state = {
        "translation_calls": [],
        "judge_calls": [],
        "fail_on_pair": None,
        "images_root": images_root,
    }

    def build_config(_config_path=None):
        return PipelineConfig.model_validate(
            {
                "app": {"data_dir": tmp_path},
                "translation": {"source": tmp_path / "unused", "policy_version": "v1", "prompt": "Translate."},
                "validation": {
                    "judge_roles": ["judge"],
                    "policy_version": "v1",
                    "judge_prompt": "Judge.",
                    "images_root": state["images_root"],
                },
                "translation_rules": {"english_words": ["leaf", "spot"]},
                "glossary": {"path": glossary, "version": "v1"},
            }
        )

    def translate(messages, info):
        payload = json.loads(messages[0].parts[-1].content)
        pair_id = questions[payload["question_english"]]
        state["translation_calls"].append(pair_id)
        if state["fail_on_pair"] == pair_id:
            state["fail_on_pair"] = None
            raise RuntimeError("Interrupted")
        if pair_id == "pair_p0":
            # Triggers blocking leftover_english rule ("leaf").
            output = {"question_vietnamese": "Bệnh nào hại cây chè leaf?", "answer_vietnamese": "Đốm lá đỏ"}
        else:
            output = {"question_vietnamese": "Bệnh nào hại cây chè?", "answer_vietnamese": "Đốm lá đỏ"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, output)])

    def judge(messages, info):
        content = messages[0].parts[-1].content
        payload = json.loads(content) if isinstance(content, str) else {}
        pair_id = questions[payload["question_english"]]
        state["judge_calls"].append(pair_id)
        if pair_id == "pair_p1":
            # Fails attempt 1 with a correction (routes to REPAIR), then fails attempt 2 (routes to HUMAN / P1).
            result = {"vote": "fail", "reason": "Awkward phrasing", "correction": "Cây chè bị bệnh gì?"}
        elif pair_id == "pair_p2":
            # Fails without correction on attempt 1 (routes directly to HUMAN / P2).
            result = {"vote": "fail", "reason": "Unclear translation"}
        else:
            result = {"vote": "pass", "reason": "Correct"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, result)])

    models = {"translation": FunctionModel(translate), "judge": FunctionModel(judge)}

    monkeypatch.setattr(main_module, "load_pipeline_config", build_config)
    monkeypatch.setattr("src.pipeline.runtime.build_models", lambda *_args, **_kwargs: models)

    return {
        "app": main_module.app,
        "tmp_path": tmp_path,
        "parquet_path": parquet_path,
        "glossary": glossary,
        "images_root": images_root,
        "state": state,
    }


def _reviews_by_pair(items: list[dict]) -> dict[str, dict]:
    return {item["target_ids"][0]: item for item in items}


def test_queue_eligibility_priorities_filters_and_image(review_env):
    with TestClient(review_env["app"]) as client:
        selection_id = _import_and_select(client, review_env["parquet_path"], sample_size=4)
        summary = _start_run(client, "run-1", selection_id, auto_repair=True)
        assert summary["status"] == "completed", summary

        listing = client.get(REVIEWS_URL, params={"run_id": "run-1", "status": "pending"})
        assert listing.status_code == 200, listing.text
        body = listing.json()
        assert body["total"] == 3
        assert body["counts_by_kind"] == {"qa_validation": 3}

        by_pair = _reviews_by_pair(body["items"])
        assert set(by_pair) == {"pair_p0", "pair_p1", "pair_p2"}

        p0, p1, p2 = by_pair["pair_p0"], by_pair["pair_p1"], by_pair["pair_p2"]
        assert p0["priority"] == "P0"
        assert p0["evidence"]["previous_pair"] is None
        assert p0["evidence"]["pair"]["judges_skipped"] is True

        assert p1["priority"] == "P1"
        assert p1["evidence"]["previous_pair"] is not None
        assert p1["evidence"]["pair"]["attempt"] == 2

        assert p2["priority"] == "P2"
        assert p2["evidence"]["previous_pair"] is None

        for review in (p0, p1, p2):
            assert review["run_id"] == "run-1"
            assert review["kind"] == "qa_validation"
            assert review["label"] is None
            assert review["reviewer"] is None
            assert review["note"] is None
            assert review["labeled_at"] is None
            assert review["edited_pair"] is None
            assert review["created_at"]
            assert isinstance(review["evidence"]["terms"], dict)
            assert review["evidence"]["terms"]

        # Priority, kind, and pagination filters.
        p0_only = client.get(
            REVIEWS_URL,
            params={"run_id": "run-1", "kind": "qa_validation", "priority": "P0", "status": "pending"},
        ).json()
        assert p0_only["total"] == 1
        assert [item["review_id"] for item in p0_only["items"]] == [p0["review_id"]]

        paged = client.get(REVIEWS_URL, params={"run_id": "run-1", "status": "pending", "limit": 1, "offset": 1}).json()
        assert paged["total"] == 3
        assert len(paged["items"]) == 1

        # Detail endpoint matches list shape; unknown ID returns 404.
        detail = client.get(f"{REVIEWS_URL}/{p1['review_id']}")
        assert detail.status_code == 200
        assert detail.json() == p1
        assert client.get(f"{REVIEWS_URL}/00000000-0000-0000-0000-000000000000").status_code == 404

        # Image endpoint returns binary bytes when present, 404 when missing.
        image_ok = client.get(f"{REVIEWS_URL}/{p0['review_id']}/image")
        assert image_ok.status_code == 200
        assert image_ok.content == PNG_BYTES

        (review_env["images_root"] / "img_p0.png").unlink()
        assert client.get(f"{REVIEWS_URL}/{p0['review_id']}/image").status_code == 404


def test_accept_edit_reject_validation_and_no_inference_side_effects(review_env):
    with TestClient(review_env["app"]) as client:
        selection_id = _import_and_select(client, review_env["parquet_path"], sample_size=4)
        _start_run(client, "run-actions", selection_id, auto_repair=True)

        folder = review_env["tmp_path"] / "api-runs" / "dry_run" / "run-actions"
        originals = {path: path.read_bytes() for path in folder.glob("*.jsonl")}
        run_before = client.get(f"{RUNS_URL}/run-actions").json()

        t_calls_before = len(review_env["state"]["translation_calls"])
        j_calls_before = len(review_env["state"]["judge_calls"])

        by_pair = _reviews_by_pair(client.get(REVIEWS_URL, params={"run_id": "run-actions"}).json()["items"])
        p0_id = by_pair["pair_p0"]["review_id"]
        p1_id = by_pair["pair_p1"]["review_id"]
        p2_id = by_pair["pair_p2"]["review_id"]

        # Blocked accept on P0 (mandatory blocking rule failure).
        blocked = client.patch(f"{REVIEWS_URL}/{p0_id}", json={"action": "accept", "reviewer": "alice"})
        assert blocked.status_code == 422
        assert isinstance(blocked.json()["detail"], list)
        assert any(item.get("severity") == "blocking" for item in blocked.json()["detail"])

        # Invalid payload shapes -> 422.
        assert client.patch(f"{REVIEWS_URL}/{p2_id}", json={"action": "accept", "reviewer": "   "}).status_code == 422
        assert client.patch(f"{REVIEWS_URL}/{p2_id}", json={"action": "reject", "reviewer": "alice"}).status_code == 422
        assert (
            client.patch(
                f"{REVIEWS_URL}/{p2_id}",
                json={"action": "accept", "reviewer": "alice", "question_vietnamese": "Extra"},
            ).status_code
            == 422
        )
        assert client.patch(f"{REVIEWS_URL}/{p0_id}", json={"action": "edit", "reviewer": "alice"}).status_code == 422

        unchanged = client.patch(
            f"{REVIEWS_URL}/{p2_id}",
            json={
                "action": "edit",
                "reviewer": "alice",
                "question_vietnamese": "Bệnh nào hại cây chè?",
                "answer_vietnamese": "Đốm lá đỏ",
            },
        )
        assert unchanged.status_code == 422
        bad_edit = client.patch(
            f"{REVIEWS_URL}/{p0_id}",
            json={
                "action": "edit",
                "reviewer": "alice",
                "question_vietnamese": "Bệnh gì hại cây chè leaf?",
                "answer_vietnamese": "Đốm lá đỏ",
            },
        )
        assert bad_edit.status_code == 422
        bad_detail = bad_edit.json()["detail"]
        assert isinstance(bad_detail, list)
        assert any(
            {"field", "rule", "details", "severity"} <= set(item) and item["rule"] == "leftover_english"
            for item in bad_detail
        )

        # Valid edit on P0 -> 200, accepted with edited_pair.
        edited = client.patch(
            f"{REVIEWS_URL}/{p0_id}",
            json={
                "action": "edit",
                "reviewer": "alice",
                "note": "Removed leftover English",
                "question_vietnamese": "Bệnh nào hại cây chè?",
                "answer_vietnamese": "Đốm lá đỏ",
            },
        )
        assert edited.status_code == 200, edited.text
        edited_body = edited.json()
        assert edited_body["label"] == "accepted"
        assert edited_body["reviewer"] == "alice"
        assert edited_body["note"] == "Removed leftover English"
        assert edited_body["labeled_at"] is not None
        assert edited_body["edited_pair"] == {
            "question_vietnamese": "Bệnh nào hại cây chè?",
            "answer_vietnamese": "Đốm lá đỏ",
        }

        # Valid accept on P2 -> 200, accepted with edited_pair=None.
        accepted = client.patch(f"{REVIEWS_URL}/{p2_id}", json={"action": "accept", "reviewer": "bob"})
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["label"] == "accepted"
        assert accepted.json()["reviewer"] == "bob"
        assert accepted.json()["edited_pair"] is None

        # Valid reject on P1 with required note -> 200, rejected.
        rejected = client.patch(
            f"{REVIEWS_URL}/{p1_id}",
            json={"action": "reject", "reviewer": "carol", "note": "Source image unclear"},
        )
        assert rejected.status_code == 200, rejected.text
        assert rejected.json()["label"] == "rejected"
        assert rejected.json()["note"] == "Source image unclear"
        assert rejected.json()["edited_pair"] is None

        # Status filters reflect labeled state.
        assert client.get(REVIEWS_URL, params={"run_id": "run-actions", "status": "pending"}).json()["total"] == 0
        assert client.get(REVIEWS_URL, params={"run_id": "run-actions", "status": "accepted"}).json()["total"] == 2
        assert client.get(REVIEWS_URL, params={"run_id": "run-actions", "status": "rejected"}).json()["total"] == 1

        # Only the effective text and verdicts change. Model usage and artifacts stay intact.
        assert len(review_env["state"]["translation_calls"]) == t_calls_before
        assert len(review_env["state"]["judge_calls"]) == j_calls_before
        expected = dict(run_before, counts_by_status={"accepted": 2, "rejected": 1, "pass": 1})
        assert client.get(RUNS_URL).json() == [expected]
        assert client.get(f"{RUNS_URL}/run-actions").json() == expected
        pairs = {pair["pair_id"]: pair for pair in client.get(f"{RUNS_URL}/run-actions/pairs").json()}
        assert pairs["pair_p0"]["status"] == "accepted"
        assert pairs["pair_p0"]["question_vietnamese"] == "Bệnh nào hại cây chè?"
        assert pairs["pair_p0"]["rule_flags"] == []
        assert pairs["pair_p1"]["status"] == "rejected"
        assert pairs["pair_p2"]["status"] == "accepted"
        assert originals and all(path.read_bytes() == data for path, data in originals.items())


def test_resume_and_restart_preserve_queue_without_duplicates(review_env):
    review_env["state"]["fail_on_pair"] = "pair_p2"
    with TestClient(review_env["app"]) as client:
        selection_id = _import_and_select(client, review_env["parquet_path"], sample_size=4)
        failed = _start_run(client, "run-resume", selection_id, processing_size=1, auto_repair=True)
        assert failed["status"] == "failed"

        before_restart = client.get(REVIEWS_URL, params={"run_id": "run-resume", "status": "pending"}).json()
        assert before_restart["total"] == 2
        p1_id = _reviews_by_pair(before_restart["items"])["pair_p1"]["review_id"]
        assert client.patch(f"{REVIEWS_URL}/{p1_id}", json={"action": "accept", "reviewer": "alice"}).status_code == 200

    # Restart app lifespan and resume the failed run.
    with TestClient(review_env["app"]) as client:
        resumed = client.post(f"{RUNS_URL}/run-resume/resume")
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["counts_by_status"] == {"pending": 1, "accepted": 1}
        assert _wait_for_run(client, "run-resume")["status"] == "completed"

        pending = client.get(REVIEWS_URL, params={"run_id": "run-resume", "status": "pending"}).json()
        accepted = client.get(REVIEWS_URL, params={"run_id": "run-resume", "status": "accepted"}).json()
        assert set(_reviews_by_pair(pending["items"])) == {"pair_p0", "pair_p2"}
        assert [item["review_id"] for item in accepted["items"]] == [p1_id]


def test_run_isolation_and_duplicate_or_concurrent_submissions(review_env):
    with TestClient(review_env["app"]) as client:
        selection_id = _import_and_select(client, review_env["parquet_path"], sample_size=4)
        _start_run(client, "run-a", selection_id, auto_repair=True)
        _start_run(client, "run-b", selection_id, auto_repair=True)

        run_a_items = client.get(REVIEWS_URL, params={"run_id": "run-a", "status": "pending"}).json()["items"]
        run_b_items = client.get(REVIEWS_URL, params={"run_id": "run-b", "status": "pending"}).json()["items"]
        assert len(run_a_items) == len(run_b_items) == 3

        target_a = _reviews_by_pair(run_a_items)["pair_p2"]["review_id"]
        assert (
            client.patch(f"{REVIEWS_URL}/{target_a}", json={"action": "accept", "reviewer": "alice"}).status_code == 200
        )
        # Duplicate submission on already-labeled review -> 409.
        assert (
            client.patch(f"{REVIEWS_URL}/{target_a}", json={"action": "accept", "reviewer": "bob"}).status_code == 409
        )
        # Run B remains untouched.
        assert client.get(REVIEWS_URL, params={"run_id": "run-b", "status": "pending"}).json()["total"] == 3

        # Concurrent submissions to the same pending review -> one 200 and one 409.
        target_b = _reviews_by_pair(run_b_items)["pair_p2"]["review_id"]
        barrier = Barrier(2)

        def submit(reviewer: str) -> int:
            barrier.wait(timeout=5)
            response = client.patch(f"{REVIEWS_URL}/{target_b}", json={"action": "accept", "reviewer": reviewer})
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(submit, ["alice", "bob"]))
        assert statuses == [200, 409]


def test_glossary_change_returns_conflict(review_env):
    with TestClient(review_env["app"]) as client:
        selection_id = _import_and_select(client, review_env["parquet_path"], sample_size=4)
        _start_run(client, "run-glossary", selection_id, auto_repair=True)
        p0_id = _reviews_by_pair(
            client.get(REVIEWS_URL, params={"run_id": "run-glossary", "status": "pending"}).json()["items"]
        )["pair_p0"]["review_id"]

        # Mutate the glossary after the run has recorded its review items.
        review_env["glossary"].write_text("source,target\ntea,trà\nred leaf spot,đốm lá đỏ\n", encoding="utf-8")

        conflict = client.patch(
            f"{REVIEWS_URL}/{p0_id}",
            json={
                "action": "edit",
                "reviewer": "alice",
                "question_vietnamese": "Bệnh nào hại cây trà?",
                "answer_vietnamese": "Đốm lá đỏ",
            },
        )
        assert conflict.status_code == 409


def test_review_console(review_env):
    playwright = pytest.importorskip("playwright.sync_api")
    application = review_env["app"]
    review_env["state"]["fail_on_pair"] = "pair_p2"
    with TestClient(application) as client:
        selection = _import_and_select(client, review_env["parquet_path"], 4)
        assert _start_run(client, "console", selection, processing_size=1)["status"] == "failed"

    frontend = Path(__file__).resolve().parents[3] / "frontend"
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"))
        context = browser.new_context(permissions=["clipboard-read", "clipboard-write"])
        page = context.new_page()
        page.set_default_timeout(5000)
        page.route("https://**/*", lambda route: route.abort())
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        try:
            with serve(StaticFiles(directory=frontend, html=True), page, 5173), serve(application, page, 8000):
                queue_url = f"http://127.0.0.1:8000{REVIEWS_URL}*status=pending*"

                def fail_queue(route):
                    route.fulfill(
                        status=503,
                        headers={"access-control-allow-origin": "http://127.0.0.1:5173"},
                        json={"detail": "The review database is unavailable."},
                    )

                page.goto("http://127.0.0.1:5173/#/runs?run=console")
                page.wait_for_url("**/#/dashboard?run=console")
                page.get_by_role("link", name="Review queue (2)").wait_for()
                page.get_by_role("button", name="Resume", exact=True).click()
                page.route(queue_url, fail_queue, times=1)
                page.get_by_role("link", name="Review queue (3)").wait_for()
                badge = page.locator('#side a[href="#/queue"] .n')
                assert badge.inner_text() == "3"
                page.get_by_role("link", name="Review queue (3)").click()
                page.get_by_text("Human review unavailable", exact=True).wait_for()
                page.get_by_role("button", name="Retry", exact=True).click()
                cards = page.locator('[data-act="q_open_review"]')
                cards.nth(2).wait_for()
                assert page.get_by_label("Filter by run").input_value() == "console"
                # Queue cards show the short display ID (REV-000N) as their heading.
                assert "REV-" in cards.first.locator(".sq-t").inner_text()
                page.get_by_label("Filter by priority").select_option("P1")
                cards.nth(1).wait_for(state="detached")
                assert "pair_p1" in cards.first.inner_text()
                page.locator('#side a[href="#/queue"]').click()
                cards.nth(2).wait_for()
                assert page.get_by_label("Filter by run").input_value() == ""
                assert page.get_by_label("Filter by priority").input_value() == ""
                cards.first.click()
                page.get_by_role("heading", name="pair_p0", exact=True).wait_for()
                # The review subtitle shows the short display ID next to kind and priority.
                page.locator(".sub").get_by_text("REV-", exact=False).first.wait_for()
                page.locator(".p-side").get_by_text("Evidence image", exact=True).wait_for()
                page.wait_for_function("document.querySelector('.p-side .review-img')?.naturalWidth > 0")
                # The IDs & metadata section has a copy button that shows a toast.
                page.locator("details summary", has_text="IDs & metadata").click()
                copy_button = page.locator('[data-act="copy_id"]').first
                copy_button.wait_for()
                copy_button.click()
                page.get_by_text("Copied", exact=True).wait_for()
                assert page.locator('[data-act="qa_prev"]').is_disabled()
                assert page.locator('[data-act="qa_next"]').is_enabled()
                page.locator('[data-act="qa_next"]').click()
                page.get_by_role("heading", name="pair_p1", exact=True).wait_for()
                page.reload()
                page.get_by_role("heading", name="pair_p1", exact=True).wait_for()
                page.get_by_text("2 / 3", exact=True).wait_for()
                assert page.locator('[data-act="qa_prev"]').is_enabled()
                page.locator('[data-act="qa_prev"]').click()
                page.get_by_role("heading", name="pair_p0", exact=True).wait_for()
                assert page.locator('[data-act="qa_accept"]').is_disabled()
                page.get_by_label("Reviewer ID").fill("reviewer-a")
                page.locator('[data-act="qa_edit"]').click()
                question = page.get_by_label("Edit Vietnamese question")
                question.fill("Cây chè leaf mắc bệnh gì?")
                page.get_by_role("button", name="Save edit").click()
                page.locator(".review-errors").first.wait_for()
                assert question.input_value() == "Cây chè leaf mắc bệnh gì?"
                question.fill("Cây chè mắc bệnh gì?")
                page.get_by_role("button", name="Save edit").click()
                page.get_by_role("heading", name="pair_p1", exact=True).wait_for()
                assert badge.inner_text() == "2"
                page.get_by_text("Repair comparison", exact=True).wait_for()
                page.locator('[data-act="qa_accept"]').click()
                page.get_by_role("heading", name="pair_p2", exact=True).wait_for()
                assert badge.inner_text() == "1"
                page.get_by_label("Review note").fill("Incorrect source")
                page.locator('[data-act="qa_reject"]').click()
                page.get_by_text("Recent decisions", exact=True).wait_for()
                page.reload()
                page.get_by_text("Recent decisions", exact=True).wait_for()
                assert "Incorrect source" in page.locator("body").inner_text()
                page.get_by_role("button", name="pair_p0", exact=True).click()
                page.get_by_text("Cây chè mắc bệnh gì?", exact=True).wait_for()
                assert page.locator('[data-act="qa_accept"]').count() == 0
                page.get_by_role("link", name="Dashboard").click()
                page.get_by_role("link", name="console", exact=True).click()
                page.get_by_role("heading", name="console", exact=True).wait_for()
                page.get_by_role("link", name="Review queue", exact=True).wait_for()
                page.get_by_role("button", name="pending 0", exact=True).wait_for()
                page.get_by_role("button", name="accepted 2", exact=True).click()
                assert page.locator(".run-entry").count() == 2
                page.get_by_role("button", name="rejected 1", exact=True).click()
                assert page.locator(".run-entry").count() == 1
                assert badge.count() == 0
                assert not errors
        except Exception:
            print(errors, page.locator("body").inner_text()[:1300])
            raise
        finally:
            context.close()
            browser.close()
    with TestClient(application) as client:
        counts = client.get(f"{RUNS_URL}/console").json()["counts_by_status"]
        assert counts == {"pass": 1, "accepted": 2, "rejected": 1}


def test_disabled_queue_and_console_preflight():
    with TestClient(main_module.app) as client:
        assert client.get(REVIEWS_URL).status_code == 503
        response = client.options(
            f"{REVIEWS_URL}/00000000-0000-0000-0000-000000000000",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "PATCH",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert response.status_code == 200


def test_initialize_adds_seq_idempotently_to_a_preexisting_table(review_database):
    """A table created before the seq column existed gains stable, unique display IDs."""
    with psycopg.connect(review_database, autocommit=True) as connection:
        connection.execute(
            """
            CREATE TABLE review_queue (
                review_id UUID PRIMARY KEY,
                run_id TEXT NOT NULL,
                attempt INTEGER NOT NULL,
                kind TEXT NOT NULL,
                target_ids TEXT[] NOT NULL,
                priority TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                label TEXT CHECK (label IN ('accepted', 'rejected')),
                reviewer TEXT,
                note TEXT,
                labeled_at TIMESTAMPTZ,
                evidence JSONB NOT NULL,
                UNIQUE (run_id, kind, target_ids, attempt)
            )
            """
        )
        for index in range(3):
            connection.execute(
                """
                INSERT INTO review_queue (review_id, run_id, attempt, kind, target_ids, priority, created_at, evidence)
                VALUES (%s, 'run1', 1, 'qa_validation', %s, 'P2', now(), '{}')
                """,
                (UUID(int=index + 1), [f"pair_{index}"]),
            )

    with ConnectionPool(review_database) as pool:
        repository = ReviewRepository(pool)
        repository.initialize()
        with pool.connection() as connection:
            first = connection.execute("SELECT review_id, seq FROM review_queue ORDER BY seq").fetchall()
        assert len(first) == 3
        seqs = [row[1] for row in first]
        assert all(seq is not None for seq in seqs)
        assert len(set(seqs)) == 3

        repository.initialize()
        with pool.connection() as connection:
            second = connection.execute("SELECT review_id, seq FROM review_queue ORDER BY seq").fetchall()
        assert second == first


def test_revision_failure_rolls_back_decision(review_env, review_database):
    with TestClient(review_env["app"]) as client:
        selection = _import_and_select(client, review_env["parquet_path"], 4)
        _start_run(client, "rollback", selection)
        item = client.get(REVIEWS_URL).json()["items"][0]
        # Refuse only the second write of the transaction in this test's isolated schema.
        with psycopg.connect(review_database) as connection:
            connection.execute("ALTER TABLE review_revisions ADD CONSTRAINT refuse_edit CHECK (false)")
        path = f"{REVIEWS_URL}/{item['review_id']}"
        response = client.patch(
            path,
            json={
                "action": "edit",
                "reviewer": "alice",
                "question_vietnamese": "Bệnh gì hại cây chè?",
                "answer_vietnamese": "Đốm lá đỏ",
            },
        )
        assert response.status_code == 503
        assert client.get(path).json() == item


def test_restart_backfills_old_run_without_model_calls(review_env, monkeypatch):
    with monkeypatch.context() as disabled:
        disabled.setattr(main_module.app_config, "review_database_url", None)
        with TestClient(review_env["app"]) as client:
            selection = _import_and_select(client, review_env["parquet_path"], 4)
            result = _start_run(client, "backfill", selection)
            assert result["counts_by_status"]["pending"] == 3
    calls = list(review_env["state"]["translation_calls"])
    with TestClient(review_env["app"]) as client:
        items = client.get(REVIEWS_URL).json()["items"]
        assert [item["priority"] for item in items] == ["P0", "P1", "P2"]
        assert items[1]["evidence"]["previous_pair"]["attempt"] == 1
        assert review_env["state"]["translation_calls"] == calls


def test_queue_recovers_failed_insert_without_restart_or_new_calls(review_env, review_database):
    with TestClient(review_env["app"]) as client:
        selection = _import_and_select(client, review_env["parquet_path"], 4)
        # PostgreSQL sequences survive rollback. Fail only the first queue write.
        with psycopg.connect(review_database) as connection:
            connection.execute("CREATE SEQUENCE insert_attempt")
            connection.execute(
                "ALTER TABLE review_queue ADD CONSTRAINT fail_once CHECK (nextval('insert_attempt') > 1)"
            )
        failed = _start_run(client, "retry", selection)
        assert failed["status"] == "failed"
        assert failed["validated"] == 4
        assert failed["counts_by_status"]["pending"] == 3
        calls = list(review_env["state"]["translation_calls"])
        reviews = client.get(REVIEWS_URL).json()["items"]
        assert len(reviews) == 3
        review_id = reviews[1]["review_id"]
        assert client.patch(f"{REVIEWS_URL}/{review_id}", json={"action": "accept", "reviewer": "bob"}).is_success
        assert client.post(f"{RUNS_URL}/retry/resume").is_success
        resumed = _wait_for_run(client, "retry")
        assert resumed["status"] == "completed"
        assert resumed["counts_by_status"] == {"pass": 1, "pending": 2, "accepted": 1}
        cancelled = client.post(f"{RUNS_URL}/retry/cancel").json()
        assert cancelled["counts_by_status"] == resumed["counts_by_status"]
        checkpoint = json.loads((review_env["tmp_path"] / "api-runs" / "retry.json").read_text())
        assert checkpoint["summary"]["counts_by_status"] == {"pass": 1, "pending": 3}
        assert client.get(REVIEWS_URL).json()["total"] == 2
        assert client.get(f"{REVIEWS_URL}/{review_id}").json()["label"] == "accepted"
        assert review_env["state"]["translation_calls"] == calls


def test_recovery_waits_for_the_chunk_checkpoint(review_env, monkeypatch):
    with monkeypatch.context() as disabled:
        disabled.setattr(main_module.app_config, "review_database_url", None)
        with TestClient(review_env["app"]) as client:
            selection = _import_and_select(client, review_env["parquet_path"], 4)
            _start_run(client, "partial", selection, processing_size=2)

    # Simulate a worker exit after the second chunk flushed its verdicts, before its checkpoint.
    path = review_env["tmp_path"] / "api-runs" / "partial.json"
    checkpoint = json.loads(path.read_text())
    checkpoint["summary"].update(status="running", validated=2, counts_by_status={"pending": 2})
    path.write_text(json.dumps(checkpoint))
    calls = list(review_env["state"]["translation_calls"])
    with TestClient(review_env["app"]) as client:
        queued = client.get(REVIEWS_URL).json()
        assert queued["total"] == 2
        assert set(_reviews_by_pair(queued["items"])) == {"pair_p0", "pair_p1"}
        assert client.post(f"{RUNS_URL}/partial/resume").is_success
        assert _wait_for_run(client, "partial")["status"] == "completed"
        assert client.get(REVIEWS_URL).json()["total"] == 3
        assert review_env["state"]["translation_calls"] == calls
