"""Stop and resume of provider batch runs through HTTP, with app restarts."""

import json
import threading
import time

from fastapi.testclient import TestClient
from provider_batch_fake import (
    RUNS_URL,
    TRANSLATION_MODEL_ID,
    resume_run,
    run_folder,
    start_run,
    wait_for_condition,
    wait_for_run,
)
from pydantic_ai.models.openai import OpenAIResponsesModel

from src.main import app


def test_resume_collects_the_old_batch_without_a_second_create(batch_pipeline, provider, tmp_path):
    """AC 3: a stop while a batch waits, then a resume collects the old batch."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "stop-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        translation_batches_before = {
            batch_id
            for batch_id, batch in provider.batches.items()
            if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
        }

    # The API stopped. The provider batch is not cancelled.
    for batch_id in translation_batches_before:
        assert provider.batches[batch_id]["status"] == "in_progress"

    provider.release()
    provider.hold = False
    with TestClient(app) as client:
        resumed = resume_run(client, "stop-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "stop-run")

    assert summary["status"] == "completed"
    # No second translation batch was created for the same requests.
    translation_batches_after = {
        batch_id
        for batch_id, batch in provider.batches.items()
        if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
    }
    assert translation_batches_after == translation_batches_before


def test_resume_after_stop_in_the_judge_wave_does_not_resend_translations(batch_pipeline, provider, tmp_path):
    """AC 3: a stop in the judge wave keeps the translations; a resume sends them no again."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "judge-stop-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        # Let the translation batch finish so the judge wave starts.
        provider.complete_model_batches(TRANSLATION_MODEL_ID)
        wait_for_condition(
            lambda: any(
                line["body"].get("model") != TRANSLATION_MODEL_ID
                for batch in provider.batches.values()
                for line in batch["lines"]
            ),
            message="No judge batch was created",
        )
        translation_batches = {
            batch_id
            for batch_id, batch in provider.batches.items()
            if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
        }

    provider.release()
    provider.hold = False
    with TestClient(app) as client:
        resumed = resume_run(client, "judge-stop-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "judge-stop-run")

    assert summary["status"] == "completed"
    # The translations were not sent again: no new translation batch exists.
    translation_batches_after = {
        batch_id
        for batch_id, batch in provider.batches.items()
        if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
    }
    assert translation_batches_after == translation_batches


def test_stop_while_create_is_in_progress_saves_the_batch_line(batch_pipeline, provider, tmp_path):
    """AC 3: a stop during batch_create still saves the line; a resume collects the batch."""
    provider.hold_create = threading.Event()
    provider.hold = True
    client = TestClient(app)
    client.__enter__()
    started = start_run(client, tmp_path, "create-stop-run", delivery="batch")
    assert started.status_code == 200, started.text
    assert provider.create_arrived.wait(5), "The create request did not arrive"

    # Exit the app in a thread: close() waits for the create to finish.
    exit_thread = threading.Thread(target=client.__exit__, args=(None, None, None))
    exit_thread.start()
    provider.hold_create.set()
    exit_thread.join(5)
    assert not exit_thread.is_alive()

    # The saved file names the batch.
    batches_file = run_folder(tmp_path, "create-stop-run") / "provider-batches.jsonl"
    assert batches_file.exists()
    lines = [json.loads(line) for line in batches_file.read_text().splitlines() if line.strip()]
    assert len(lines) == 1
    saved_batch_id = lines[0]["batch"]["id"]
    assert saved_batch_id in provider.batches

    provider.release()
    provider.hold = False
    with TestClient(app) as client:
        resumed = resume_run(client, "create-stop-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "create-stop-run")

    assert summary["status"] == "completed"


def test_no_new_batch_is_created_after_a_stop(batch_pipeline, provider, tmp_path):
    """AC 3: after a stop, a resume creates no new batch for requests with a saved batch."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "no-new-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        translation_batches_before = {
            batch_id
            for batch_id, batch in provider.batches.items()
            if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
        }

    with TestClient(app) as client:
        resumed = resume_run(client, "no-new-run")
        assert resumed.status_code == 200, resumed.text
        # While the old batch is still held, the resume waits for it.
        # No new translation batch appears.
        wait_for_condition(
            lambda: client.get(f"{RUNS_URL}/no-new-run").json()["status"] == "running",
            message="Run did not start",
        )
        time.sleep(0.2)
        translation_batches_during = {
            batch_id
            for batch_id, batch in provider.batches.items()
            if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
        }
        assert translation_batches_during == translation_batches_before
        provider.release()
        provider.hold = False
        summary = wait_for_run(client, "no-new-run")

    assert summary["status"] == "completed"
    translation_batches_after = {
        batch_id
        for batch_id, batch in provider.batches.items()
        if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
    }
    assert translation_batches_after == translation_batches_before


def test_a_truncated_last_line_does_not_break_the_resume(batch_pipeline, provider, tmp_path):
    """AC 3: a crash can cut the last line; the resume skips it and a later line is readable."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "truncated-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")

    # Simulate a crash: cut the last line in the middle.
    batches_file = run_folder(tmp_path, "truncated-run") / "provider-batches.jsonl"
    content = batches_file.read_bytes()
    last_newline = content.rfind(b"\n", 0, len(content) - 1)
    truncated = content[: last_newline + 1] + content[last_newline + 1 :][:20]
    batches_file.write_bytes(truncated)

    # The resume skips the truncated line and sends the request again.
    with TestClient(app) as client:
        resumed = resume_run(client, "truncated-run")
        assert resumed.status_code == 200, resumed.text
        wait_for_condition(lambda: len(provider.batches) > 1, message="No new batch was created")

    # A further resume reads the line written after the truncated one.
    provider.release()
    provider.hold = False
    with TestClient(app) as client:
        resumed = resume_run(client, "truncated-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "truncated-run")

    assert summary["status"] == "completed"


def test_a_refused_resume_changes_neither_batch_file(batch_pipeline, provider, tmp_path, monkeypatch):
    """AC 2: a resume refused for a model without a batch API leaves both files unchanged."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "refused-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")

    folder = run_folder(tmp_path, "refused-run")
    batches_before = (folder / "provider-batches.jsonl").read_bytes()
    responses_before = (folder / "responses.jsonl").read_bytes() if (folder / "responses.jsonl").exists() else None

    monkeypatch.setattr(OpenAIResponsesModel, "batch_max_requests", None)
    with TestClient(app) as client:
        resumed = resume_run(client, "refused-run")
        assert resumed.status_code == 409, resumed.text

    assert (folder / "provider-batches.jsonl").read_bytes() == batches_before
    responses_after = (folder / "responses.jsonl").read_bytes() if (folder / "responses.jsonl").exists() else None
    assert responses_after == responses_before
