"""Repair waves and token costs of provider batch delivery through HTTP."""

import json

from fastapi.testclient import TestClient
from provider_batch_fake import (
    OTHER_JUDGE_MODEL_ID,
    SHARED_JUDGE_MODEL_ID,
    TRANSLATION_MODEL_ID,
    start_run,
    wait_for_run,
)

from src.main import app


def test_repair_requests_share_one_batch_with_their_own_feedback(batch_pipeline, provider, tmp_path):
    provider.judge_fail_corrections = {"What a": "Fix A", "What c": "Fix C"}
    provider.translation_output_overrides = {
        "repair_feedback": {"question_vietnamese": "Câu đã sửa?", "answer_vietnamese": "Đã sửa"}
    }
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "repair-run", delivery="batch", auto_repair=True)
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "repair-run")

    assert summary["status"] == "completed"

    translation_lines = provider.batch_lines(TRANSLATION_MODEL_ID)
    translation_batches = {batch_id for batch_id, _ in translation_lines}
    assert len(translation_batches) == 2

    repair_lines = [
        (batch_id, line) for batch_id, line in translation_lines if "repair_feedback" in json.dumps(line["body"])
    ]
    assert len({batch_id for batch_id, _ in repair_lines}) == 1
    assert len(repair_lines) == 2
    repair_bodies = [json.dumps(line["body"]) for _, line in repair_lines]
    assert any("Fix A" in body for body in repair_bodies)
    assert any("Fix C" in body for body in repair_bodies)

    shared_batches = {batch_id for batch_id, _ in provider.batch_lines(SHARED_JUDGE_MODEL_ID)}
    assert len(shared_batches) == 2
    other_batches = {batch_id for batch_id, _ in provider.batch_lines(OTHER_JUDGE_MODEL_ID)}
    assert len(other_batches) == 2


def test_a_completed_batch_run_shows_all_tokens_at_half_the_live_cost(batch_pipeline, provider, tmp_path):
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "cost-batch-run", delivery="batch")
        assert started.status_code == 200, started.text
        batch_summary = wait_for_run(client, "cost-batch-run")

    assert batch_summary["status"] == "completed"
    usage = {entry["model"]: entry for entry in batch_summary["usage"]}

    # Two equal pairs are one provider request, so its tokens count once.
    # Translation: pairs a and b share one request, pair c is another: 2 requests.
    assert usage[TRANSLATION_MODEL_ID]["input_tokens"] == 2000
    assert usage[TRANSLATION_MODEL_ID]["output_tokens"] == 200
    # Shared judge model: judge_a and judge_b each send 2 requests (a/b once, c once): 4 requests.
    assert usage[SHARED_JUDGE_MODEL_ID]["input_tokens"] == 4000
    assert usage[SHARED_JUDGE_MODEL_ID]["output_tokens"] == 400
    # Other judge model: judge_c sends 2 requests: 2 requests.
    assert usage[OTHER_JUDGE_MODEL_ID]["input_tokens"] == 2000
    assert usage[OTHER_JUDGE_MODEL_ID]["output_tokens"] == 200

    # The batch cost is half of the live cost at the same prices for the same tokens.
    # Expected live costs by hand, in USD, then halved:
    # gpt-6-luna: (2000 * 1.0 + 200 * 2.0) / 1e6 = 0.0024, halved: 0.0012
    assert abs(usage[TRANSLATION_MODEL_ID]["cost_usd"] - 0.0012) < 1e-9
    # gpt-5.5: (4000 * 3.0 + 400 * 4.0) / 1e6 = 0.0136, halved: 0.0068
    assert abs(usage[SHARED_JUDGE_MODEL_ID]["cost_usd"] - 0.0068) < 1e-9
    # gpt-6-sol: (2000 * 5.0 + 200 * 6.0) / 1e6 = 0.0112, halved: 0.0056
    assert abs(usage[OTHER_JUDGE_MODEL_ID]["cost_usd"] - 0.0056) < 1e-9
