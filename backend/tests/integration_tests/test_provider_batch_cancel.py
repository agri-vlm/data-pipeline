"""Cancel of provider batch runs through HTTP."""

import threading
import time

import pytest
from fastapi.testclient import TestClient
from provider_batch_fake import (
    RUNS_URL,
    TRANSLATION_MODEL_ID,
    cancel_run,
    pipeline_config,
    resume_run,
    start_run,
    wait_for_condition,
    wait_for_run,
    write_pipeline,
)

from src.main import app


def cancel_paths(fake) -> list[str]:
    """The paths of every cancel request the provider received."""
    return [
        request["path"]
        for request in fake.requests
        if request["method"] == "POST" and request["path"].endswith("/cancel")
    ]


def test_cancel_returns_without_waiting_for_the_poll_interval(tmp_path, monkeypatch, provider):
    """AC 4: a cancel interrupts the poll at once, cancels the batch, and keeps finished pairs."""
    config = pipeline_config(provider_batches=True, poll_seconds=10.0)
    write_pipeline(tmp_path, monkeypatch, config)
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "cancel-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")

        before = time.monotonic()
        cancelled = cancel_run(client, "cancel-run")
        elapsed = time.monotonic() - before

        assert cancelled.status_code == 200, cancelled.text
        assert elapsed < 5.0, f"Cancel took {elapsed:.1f}s, waited for the poll interval"
        assert cancelled.json()["status"] == "cancelled"
        # Finished pairs stay visible.
        assert client.get(f"{RUNS_URL}/cancel-run/pairs").status_code == 200

    # The provider got the cancel of the batch.
    assert len(cancel_paths(provider)) > 0
    for batch in provider.batches.values():
        assert batch["status"] == "cancelled"


def test_cancel_right_after_resume_cancels_the_previous_batch(batch_pipeline, provider, tmp_path):
    """AC 4: a cancel before the first request of a resume still cancels the saved batch."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "resume-cancel-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        old_batch_ids = set(provider.batches.keys())

    with TestClient(app) as client:
        resumed = resume_run(client, "resume-cancel-run")
        assert resumed.status_code == 200, resumed.text
        cancelled = cancel_run(client, "resume-cancel-run")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"

    paths = cancel_paths(provider)
    for batch_id in old_batch_ids:
        assert any(batch_id in path for path in paths), f"No cancel for {batch_id}"


@pytest.mark.parametrize("status", [500, 401])
def test_an_unconfirmed_cancel_leaves_an_error_text(batch_pipeline, provider, tmp_path, status):
    """AC 4: HTTP 500 or 401 on cancel: the run is cancelled with an error text."""
    provider.hold = True
    provider.fail_cancel_status = status
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "cancel-fail-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        cancelled = cancel_run(client, "cancel-fail-run")

    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["error"] is not None
    assert "did not confirm" in body["error"]


def test_a_cancel_of_an_ended_batch_gives_no_error_text(batch_pipeline, provider, tmp_path):
    """AC 4: HTTP 409 on cancel means the batch ended before, so there is no error text."""
    provider.hold = True
    provider.fail_cancel_status = 409
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "cancel-ended-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        cancelled = cancel_run(client, "cancel-ended-run")

    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["error"] is None


def test_a_second_cancel_does_not_cancel_the_next_resume(batch_pipeline, provider, tmp_path):
    """AC 4: a second cancel while the first waits for the provider changes nothing."""
    provider.hold = True
    provider.hold_cancel = threading.Event()
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "double-cancel-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")

        first = threading.Thread(target=cancel_run, args=(client, "double-cancel-run"))
        first.start()
        assert provider.cancel_arrived.wait(5), "The first cancel did not reach the provider"
        second = threading.Thread(target=cancel_run, args=(client, "double-cancel-run"))
        second.start()
        provider.hold_cancel.set()
        first.join(5)
        second.join(5)

    provider.release()
    provider.hold = False
    with TestClient(app) as client:
        resumed = resume_run(client, "double-cancel-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "double-cancel-run")

    assert summary["status"] == "completed"


def test_resume_of_a_cancelled_run_sends_only_what_has_no_result(batch_pipeline, provider, tmp_path):
    """AC 4, AC 5: a resume after a cancel sends only the requests without a result."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "cancel-resume-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        # Let the translation batch finish so its results are saved.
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
        cancelled = cancel_run(client, "cancel-resume-run")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"

    provider.release()
    provider.hold = False
    with TestClient(app) as client:
        resumed = resume_run(client, "cancel-resume-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "cancel-resume-run")

    assert summary["status"] == "completed"
    # The translations were not sent again.
    translation_batches_after = {
        batch_id
        for batch_id, batch in provider.batches.items()
        if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
    }
    assert translation_batches_after == translation_batches


def test_an_unconfirmed_cancel_is_retryable(batch_pipeline, provider, tmp_path):
    """M6: a cancel that the provider does not confirm stays failed; a second cancel retries it."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "retry-cancel-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        old_batch_ids = set(provider.batches.keys())

    # The app stopped. The run has no live task but the provider batches are still pending.
    provider.fail_cancel_status = 500
    with TestClient(app) as client:
        first = cancel_run(client, "retry-cancel-run")
        assert first.status_code == 200, first.text
        body = first.json()
        # The unconfirmed cancel keeps the run failed with an error text, not cleanly cancelled.
        assert body["status"] == "failed"
        assert "did not confirm" in body["error"]

    # The provider batches are still pending: the cancel was not confirmed.
    for batch_id in old_batch_ids:
        assert provider.batches[batch_id]["status"] == "in_progress"

    # A second cancel retries the batch_cancel and succeeds this time.
    provider.fail_cancel_status = None
    with TestClient(app) as client:
        second = cancel_run(client, "retry-cancel-run")
        assert second.status_code == 200, second.text
        body = second.json()
        assert body["status"] == "cancelled"
        # A clean cancel clears the stale error text.
        assert body["error"] is None

    # The provider got the cancel for each saved batch on the second attempt.
    paths = cancel_paths(provider)
    for batch_id in old_batch_ids:
        assert any(batch_id in path for path in paths), f"No cancel for {batch_id}"
    for batch_id in old_batch_ids:
        assert provider.batches[batch_id]["status"] == "cancelled"
