"""Provider batch delivery through HTTP, with a fake OpenAI provider at its HTTP boundary."""

import json

from fastapi.testclient import TestClient
from provider_batch_fake import (
    JUDGE_ROLES,
    OTHER_JUDGE_MODEL_ID,
    PAIR_COUNT,
    RUNS_URL,
    SHARED_JUDGE_MODEL_ID,
    TRANSLATION_MODEL_ID,
    pipeline_config,
    start_run,
    wait_for_run,
    write_pipeline,
)
from pydantic_ai.models.openai import OpenAIResponsesModel

from src.main import app


def test_a_batch_run_completes_its_waves_in_provider_batches(batch_pipeline, provider, tmp_path):
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "batch-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "batch-run")
        pairs = client.get(f"{RUNS_URL}/batch-run/pairs").json()

    assert summary["status"] == "completed"
    assert summary["processing_size"] == PAIR_COUNT
    assert len(pairs) == PAIR_COUNT
    for pair in pairs:
        votes = pair["judge_votes"]
        assert [vote["role"] for vote in votes] == JUDGE_ROLES
        assert all(vote["status"] == "valid" and vote["vote"] == "pass" for vote in votes)
        models = {vote["role"]: vote["model"] for vote in votes}
        assert models["judge_a"] == models["judge_b"] == SHARED_JUDGE_MODEL_ID
        assert models["judge_c"] == OTHER_JUDGE_MODEL_ID
    assert provider.requests_to("/v1/responses") == []

    translation_lines = provider.batch_lines(TRANSLATION_MODEL_ID)
    assert len({batch_id for batch_id, _ in translation_lines}) == 1
    assert len(translation_lines) == 2

    shared_lines = provider.batch_lines(SHARED_JUDGE_MODEL_ID)
    assert len({batch_id for batch_id, _ in shared_lines}) == 1
    assert len(shared_lines) == 4
    assert len({line["custom_id"] for _, line in shared_lines}) == 4
    assert len({json.dumps(line["body"], sort_keys=True) for _, line in shared_lines}) == 2

    other_lines = provider.batch_lines(OTHER_JUDGE_MODEL_ID)
    assert len({batch_id for batch_id, _ in other_lines}) == 1
    assert len(other_lines) == 2


def test_a_model_without_a_batch_api_refuses_the_start(batch_pipeline, provider, tmp_path, monkeypatch):
    monkeypatch.setattr(OpenAIResponsesModel, "batch_max_requests", None)
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "no-batch-run", delivery="batch")
        missing = client.get(f"{RUNS_URL}/no-batch-run")

    assert started.status_code == 409, started.text
    assert TRANSLATION_MODEL_ID in started.text
    assert missing.status_code == 404
    assert provider.requests == []


def test_settings_the_batch_api_rejects_refuse_the_start_before_any_batch(tmp_path, monkeypatch, provider):
    """AC 2: a dry-run encode fails fast on `timeout`, so no run starts and no money is spent."""
    config = pipeline_config(provider_batches=True)
    config["models"]["translation"]["settings"]["timeout"] = 30
    write_pipeline(tmp_path, monkeypatch, config)
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "rejected-settings-run", delivery="batch")
        missing = client.get(f"{RUNS_URL}/rejected-settings-run")

    assert started.status_code == 409, started.text
    assert "timeout" in started.text
    assert missing.status_code == 404
    assert provider.requests == []


def test_a_refused_file_upload_fails_the_run(batch_pipeline, provider, tmp_path):
    provider.fail_file_upload_status = 404
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "failed-upload-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "failed-upload-run")

    assert summary["status"] == "failed"
    assert summary["error"]
    assert provider.requests_to("/v1/responses") == []


def test_a_request_without_delivery_sends_live_requests(live_pipeline, provider, tmp_path):
    provider.live = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "live-run", delivery=None)
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "live-run")
        pairs = client.get(f"{RUNS_URL}/live-run/pairs").json()

    assert summary["status"] == "completed"
    assert len(pairs) == PAIR_COUNT
    assert provider.requests_to("/v1/responses") != []
    assert provider.requests_to("/v1/files") == []
    assert provider.requests_to("/v1/batches") == []
