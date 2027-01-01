"""Step 2: run lifecycle hardening for provider batch delivery through HTTP."""

from fastapi.testclient import TestClient
from provider_batch_fake import (
    OTHER_JUDGE_MODEL_ID,
    RUNS_URL,
    SHARED_JUDGE_MODEL_ID,
    TRANSLATION_MODEL_ID,
    cancel_run,
    resume_run,
    run_folder,
    start_run,
    wait_for_condition,
    wait_for_run,
)
from pydantic_ai.models.openai import OpenAIResponsesModel

from src.main import app
from src.runs.checkpoints import Checkpoints


def cancel_paths(fake) -> list[str]:
    """The paths of every cancel request the provider received."""
    return [
        request["path"]
        for request in fake.requests
        if request["method"] == "POST" and request["path"].endswith("/cancel")
    ]


def test_cancel_on_a_stopped_run_cancels_the_saved_provider_batches(batch_pipeline, provider, tmp_path):
    """AC 4: a cancel on a stopped run with pending batches cancels them at the provider."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "stopped-cancel-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        old_batch_ids = set(provider.batches.keys())

    # The app stopped. The run has no live task but the provider batches are still pending.
    for batch_id in old_batch_ids:
        assert provider.batches[batch_id]["status"] == "in_progress"

    with TestClient(app) as client:
        cancelled = cancel_run(client, "stopped-cancel-run")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"

    # The provider got the cancel for each saved batch.
    paths = cancel_paths(provider)
    for batch_id in old_batch_ids:
        assert any(batch_id in path for path in paths), f"No cancel for {batch_id}"
    for batch_id in old_batch_ids:
        assert provider.batches[batch_id]["status"] == "cancelled"


def test_cancel_on_a_stopped_live_run_does_not_touch_the_provider(live_pipeline, provider, tmp_path):
    """AC 4: a cancel on a stopped live run sends no provider cancel."""
    provider.live = True
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "stopped-live-run", delivery=None)
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.requests_to("/v1/responses")) > 0, message="No live request")

    with TestClient(app) as client:
        cancelled = cancel_run(client, "stopped-live-run")
        assert cancelled.status_code == 200, cancelled.text

    assert cancel_paths(provider) == []


def test_shutdown_does_not_cancel_provider_batches_and_resume_collects_them(batch_pipeline, provider, tmp_path):
    """AC 3: closing the app stops local polling but leaves the provider batches running."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "shutdown-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        translation_batches_before = {
            batch_id
            for batch_id, batch in provider.batches.items()
            if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
        }

    # The app closed. The provider batches must NOT be cancelled.
    for batch_id in translation_batches_before:
        assert provider.batches[batch_id]["status"] == "in_progress"
    assert cancel_paths(provider) == []

    provider.release()
    provider.hold = False
    with TestClient(app) as client:
        resumed = resume_run(client, "shutdown-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "shutdown-run")

    assert summary["status"] == "completed"
    # No new translation batch was created: the resume collected the same provider batches.
    translation_batches_after = {
        batch_id
        for batch_id, batch in provider.batches.items()
        if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
    }
    assert translation_batches_after == translation_batches_before


def test_one_judge_model_failure_resume_resubmits_only_that_model(batch_pipeline, provider, tmp_path):
    """AC 5: one judge model fails retryably; a resume resends only its requests."""
    provider.judge_error_statuses = {OTHER_JUDGE_MODEL_ID: 500}
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "judge-partial-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "judge-partial-run")

    assert summary["status"] == "failed"
    shared_before = {batch_id for batch_id, _ in provider.batch_lines(SHARED_JUDGE_MODEL_ID)}
    other_before = {batch_id for batch_id, _ in provider.batch_lines(OTHER_JUDGE_MODEL_ID)}

    provider.judge_error_statuses = {}
    with TestClient(app) as client:
        resumed = resume_run(client, "judge-partial-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "judge-partial-run")

    assert summary["status"] == "completed"
    # The shared judge model was not resubmitted: its batches are unchanged.
    shared_after = {batch_id for batch_id, _ in provider.batch_lines(SHARED_JUDGE_MODEL_ID)}
    assert shared_after == shared_before
    # The failing judge model was resubmitted: exactly one new batch exists.
    other_after = {batch_id for batch_id, _ in provider.batch_lines(OTHER_JUDGE_MODEL_ID)}
    assert len(other_after) == len(other_before) + 1


def test_crash_after_cache_write_before_checkpoint_save_accounts_usage_on_resume(
    batch_pipeline, provider, tmp_path, monkeypatch
):
    """AC 5: a hard crash after the response cache write but before the checkpoint save.

    On resume the cached responses are metered exactly once: no token is lost or counted twice,
    and no JSONL row is duplicated.
    """
    original_save = Checkpoints.save

    def crash_on_any_progress_save(self, checkpoint):
        """Simulate a hard disk failure: only the pristine initial checkpoint can be saved."""
        if (
            checkpoint.summary.translated > 0
            or checkpoint.summary.validated > 0
            or checkpoint.summary.status != "running"
            or any(checkpoint.metered_cache_keys.values())
        ):
            raise OSError("Simulated disk failure")
        return original_save(self, checkpoint)

    monkeypatch.setattr(Checkpoints, "save", crash_on_any_progress_save)

    with TestClient(app) as client:
        started = start_run(client, tmp_path, "crash-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "crash-run")

    assert summary["status"] == "failed"

    # The translations and the cached responses are on disk from before the crash.
    folder = run_folder(tmp_path, "crash-run")
    translations_before = (folder / "translations.jsonl").read_text().strip().split("\n")
    assert len(translations_before) > 0
    assert (folder / "responses.jsonl").exists()

    # Resume with working saves. Restore only the save patch, not the fixture patches.
    monkeypatch.setattr(Checkpoints, "save", original_save)
    with TestClient(app) as client:
        resumed = resume_run(client, "crash-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "crash-run")

    assert summary["status"] == "completed"

    # No duplicate translation rows.
    translations_after = (folder / "translations.jsonl").read_text().strip().split("\n")
    assert len(translations_after) == len(translations_before)

    # The token counts are accurate: each cached response is metered exactly once.
    # Same expectations as the uninterrupted batch cost test.
    usage = {entry["model"]: entry for entry in summary["usage"]}
    assert usage[TRANSLATION_MODEL_ID]["input_tokens"] == 2000
    assert usage[TRANSLATION_MODEL_ID]["output_tokens"] == 200
    assert usage[SHARED_JUDGE_MODEL_ID]["input_tokens"] == 4000
    assert usage[SHARED_JUDGE_MODEL_ID]["output_tokens"] == 400
    assert usage[OTHER_JUDGE_MODEL_ID]["input_tokens"] == 2000
    assert usage[OTHER_JUDGE_MODEL_ID]["output_tokens"] == 200


def test_run_summary_shows_delivery_and_pending_batches(batch_pipeline, provider, tmp_path):
    """The run summary exposes the delivery mode and the pending provider batches."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "delivery-run", delivery="batch")
        assert started.status_code == 200, started.text
        assert started.json()["delivery"] == "batch"
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")

        summary = client.get(f"{RUNS_URL}/delivery-run").json()
        assert summary["delivery"] == "batch"
        assert summary["pending_batches"] is not None
        assert summary["pending_batches"]["count"] > 0
        assert summary["pending_batches"]["phase"] == "in_progress"
        assert summary["pending_batches"]["oldest_created_at"] is not None

    provider.release()
    provider.hold = False
    with TestClient(app) as client:
        resumed = resume_run(client, "delivery-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "delivery-run")

    assert summary["status"] == "completed"
    assert summary["delivery"] == "batch"
    # No pending batches after completion.
    assert summary["pending_batches"] is None


def test_live_run_has_live_delivery_and_no_pending_batches(live_pipeline, provider, tmp_path):
    """A live run reports delivery=live and no pending batches."""
    provider.live = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "live-delivery-run", delivery=None)
        assert started.status_code == 200, started.text
        assert started.json()["delivery"] == "live"
        summary = wait_for_run(client, "live-delivery-run")

    assert summary["status"] == "completed"
    assert summary["delivery"] == "live"
    assert summary["pending_batches"] is None


def test_pipeline_config_reports_batch_delivery_capability(batch_pipeline, provider, tmp_path):
    """The pipeline config reports that all participating models support batch delivery."""
    with TestClient(app) as client:
        config = client.get("/api/v1/pipeline/config").json()
    assert config["capabilities"]["batch_delivery"] is True


def test_pipeline_config_reports_no_batch_delivery_when_a_model_lacks_it(
    batch_pipeline, provider, tmp_path, monkeypatch
):
    """A model without a batch API turns off the batch_delivery capability."""
    monkeypatch.setattr(OpenAIResponsesModel, "batch_max_requests", None)
    with TestClient(app) as client:
        config = client.get("/api/v1/pipeline/config").json()
    assert config["capabilities"]["batch_delivery"] is False


def test_metered_cache_keys_do_not_leak_into_the_http_response(batch_pipeline, provider, tmp_path):
    """The internal dedup cache keys stay in the checkpoint, not in the public RunSummary."""
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "no-leak-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "no-leak-run")

    assert summary["status"] == "completed"
    # The public usage entries carry only the totals, never the internal dedup keys.
    for entry in summary["usage"]:
        assert set(entry.keys()) == {"model", "input_tokens", "output_tokens", "cost_usd", "quota_error"}
    # The checkpoint on disk does persist the dedup keys for the next resume.
    checkpoints = Checkpoints(tmp_path / "api-runs")
    checkpoint = checkpoints.load("no-leak-run")
    assert checkpoint is not None
    assert any(keys for keys in checkpoint.metered_cache_keys.values())


def test_crash_resume_with_a_dated_provider_model_name_preserves_usage(batch_pipeline, provider, tmp_path, monkeypatch):
    """M5: a provider that answers with a dated model name does not lose usage on a crash resume.

    The cache records the configured model name alongside each response, so
    _reconstruct_usage() finds the meter by the configured name, not the dated one.
    """
    provider.response_model_override = "gpt-6-luna-2026-08-07"
    original_save = Checkpoints.save

    def crash_on_any_progress_save(self, checkpoint):
        """Simulate a hard disk failure: only the pristine initial checkpoint can be saved."""
        if (
            checkpoint.summary.translated > 0
            or checkpoint.summary.validated > 0
            or checkpoint.summary.status != "running"
            or any(checkpoint.metered_cache_keys.values())
        ):
            raise OSError("Simulated disk failure")
        return original_save(self, checkpoint)

    monkeypatch.setattr(Checkpoints, "save", crash_on_any_progress_save)

    with TestClient(app) as client:
        started = start_run(client, tmp_path, "dated-model-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "dated-model-run")

    assert summary["status"] == "failed"

    # Resume with working saves.
    monkeypatch.setattr(Checkpoints, "save", original_save)
    with TestClient(app) as client:
        resumed = resume_run(client, "dated-model-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "dated-model-run")

    assert summary["status"] == "completed"

    # The usage is attributed to the configured model names, not the dated provider name.
    usage = {entry["model"]: entry for entry in summary["usage"]}
    assert TRANSLATION_MODEL_ID in usage
    assert "gpt-6-luna-2026-08-07" not in usage
    # Full usage and cost are preserved: same expectations as the uninterrupted batch cost test.
    assert usage[TRANSLATION_MODEL_ID]["input_tokens"] == 2000
    assert usage[TRANSLATION_MODEL_ID]["output_tokens"] == 200
    assert usage[SHARED_JUDGE_MODEL_ID]["input_tokens"] == 4000
    assert usage[SHARED_JUDGE_MODEL_ID]["output_tokens"] == 400
    assert usage[OTHER_JUDGE_MODEL_ID]["input_tokens"] == 2000
    assert usage[OTHER_JUDGE_MODEL_ID]["output_tokens"] == 200
