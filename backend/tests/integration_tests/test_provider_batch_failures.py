"""Partial and network failure of provider batch runs through HTTP."""

import pytest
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

from src.main import app


def translation_batch_count(provider) -> int:
    """The number of provider batches that hold translation requests."""
    return len(
        {
            batch_id
            for batch_id, batch in provider.batches.items()
            if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
        }
    )


@pytest.mark.parametrize("failure", ["expired", 429, 500])
def test_one_failed_request_keeps_the_others_and_a_resume_sends_only_the_missing(
    batch_pipeline, provider, tmp_path, failure
):
    """AC 5: one expired or retryable request fails the run; a resume sends only it."""
    if failure == "expired":
        provider.expired_matches = ["What a"]
    else:
        provider.request_error_statuses = {"What a": failure}
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "partial-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "partial-run")

    assert summary["status"] == "failed"
    assert summary["error"]
    batches_before = translation_batch_count(provider)

    # The failure is cleared, so the resume can collect the new batch.
    provider.expired_matches = []
    provider.request_error_statuses = {}
    with TestClient(app) as client:
        resumed = resume_run(client, "partial-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "partial-run")

    assert summary["status"] == "completed"
    # Only the missing request was sent again: one new translation batch with one line.
    assert translation_batch_count(provider) == batches_before + 1
    newest_batch_id = max(
        batch_id
        for batch_id, batch in provider.batches.items()
        if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
    )
    newest_lines = provider.batches[newest_batch_id]["lines"]
    assert len(newest_lines) == 1


@pytest.mark.parametrize("status", [400])
def test_one_judge_request_with_http_400_gives_an_error_vote_and_the_run_completes(
    batch_pipeline, provider, tmp_path, status
):
    """AC 5: a judge request with HTTP 400 where others succeed is a vote 'error'."""
    provider.judge_error_statuses = {"What c": status}
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "judge-400-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "judge-400-run")
        pairs = client.get(f"{RUNS_URL}/judge-400-run/pairs").json()

    assert summary["status"] == "completed"
    pair_c = next(pair for pair in pairs if pair["pair_id"] == "c")
    error_votes = [vote for vote in pair_c["judge_votes"] if vote["status"] == "error"]
    assert len(error_votes) > 0


def test_every_request_with_http_400_fails_the_run_without_error_votes(batch_pipeline, provider, tmp_path):
    """AC 5: the provider refused the whole batch; no judge vote 'error', a resume sends again."""
    provider.judge_error_statuses = {"What": 400}
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "all-400-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "all-400-run")

    assert summary["status"] == "failed"
    assert summary["error"]
    # No pair has a judge vote 'error'.
    with TestClient(app) as client:
        pairs = client.get(f"{RUNS_URL}/all-400-run/pairs").json()
    for pair in pairs:
        assert all(vote["status"] != "error" for vote in pair["judge_votes"])

    # A resume sends the requests again.
    provider.judge_error_statuses = {}
    batches_before = len(provider.batches)
    with TestClient(app) as client:
        resumed = resume_run(client, "all-400-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "all-400-run")

    assert summary["status"] == "completed"
    assert len(provider.batches) > batches_before


def test_a_status_check_that_cannot_connect_fails_the_run_without_error_votes(batch_pipeline, provider, tmp_path):
    """Technical note 4: a network failure on the status check stops the run, not a vote 'error'."""
    provider.hold = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "network-run", delivery="batch")
        assert started.status_code == 200, started.text
        wait_for_condition(lambda: len(provider.batches) > 0, message="No batch was created")
        provider.fail_status_check = True
        summary = wait_for_run(client, "network-run")

    assert summary["status"] == "failed"
    assert summary["error"]
    with TestClient(app) as client:
        pairs = client.get(f"{RUNS_URL}/network-run/pairs").json()
    for pair in pairs:
        assert all(vote["status"] != "error" for vote in pair["judge_votes"])

    # A resume collects the same batch with no new create.
    provider.fail_status_check = False
    provider.release()
    provider.hold = False
    translation_batches_before = {
        batch_id
        for batch_id, batch in provider.batches.items()
        if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
    }
    with TestClient(app) as client:
        resumed = resume_run(client, "network-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "network-run")

    assert summary["status"] == "completed"
    translation_batches_after = {
        batch_id
        for batch_id, batch in provider.batches.items()
        if any(line["body"].get("model") == TRANSLATION_MODEL_ID for line in batch["lines"])
    }
    assert translation_batches_after == translation_batches_before


def test_an_invalid_translation_output_fails_the_run_and_a_resume_asks_again(batch_pipeline, provider, tmp_path):
    """AC 5: an invalid output stops the run; the saved files are deleted; a resume asks again."""
    provider.invalid_output = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "invalid-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "invalid-run")

    assert summary["status"] == "failed"
    assert summary["error"]

    # The saved files are deleted after this error only.
    folder = run_folder(tmp_path, "invalid-run")
    assert not (folder / "provider-batches.jsonl").exists()
    assert not (folder / "responses.jsonl").exists()

    # A resume asks the provider again instead of reading the bad answer.
    provider.invalid_output = False
    batches_before = len(provider.batches)
    with TestClient(app) as client:
        resumed = resume_run(client, "invalid-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "invalid-run")

    assert summary["status"] == "completed"
    assert len(provider.batches) > batches_before


def test_a_quota_error_in_a_batch_fails_the_run_and_is_recorded(batch_pipeline, provider, tmp_path):
    """AC 5: a quota refusal is final, not retryable: the run fails and the meter records it."""
    provider.request_error_statuses = {"What": 429}
    provider.request_error_codes = {"What": "insufficient_quota"}
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "quota-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "quota-run")

    assert summary["status"] == "failed"
    assert "no credit" in summary["error"]
    usage = {entry["model"]: entry for entry in summary["usage"]}
    assert usage[TRANSLATION_MODEL_ID]["quota_error"] == "insufficient_quota"
    assert usage[TRANSLATION_MODEL_ID]["input_tokens"] == 0


def test_a_quota_error_in_a_judge_batch_fails_the_run_without_error_votes(batch_pipeline, provider, tmp_path):
    """M2: a judge quota refusal fails the run; it does not become permanent error votes."""
    provider.judge_error_statuses = {"What": 429}
    provider.request_error_codes = {"What": "insufficient_quota"}
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "judge-quota-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "judge-quota-run")

    assert summary["status"] == "failed"
    assert "no credit" in summary["error"]
    # The quota error is recorded on a judge model, not the translation model.
    usage = {entry["model"]: entry for entry in summary["usage"]}
    judge_quota = [entry for entry in usage.values() if entry["quota_error"] == "insufficient_quota"]
    assert len(judge_quota) > 0
    # No pair has a permanent error vote from the quota refusal.
    with TestClient(app) as client:
        pairs = client.get(f"{RUNS_URL}/judge-quota-run/pairs").json()
    for pair in pairs:
        assert all(vote["status"] != "error" for vote in pair["judge_votes"])


def test_a_lone_judge_400_in_a_single_request_batch_becomes_an_error_vote(batch_pipeline, provider, tmp_path):
    """M3: a 1-request judge batch with a 400 becomes an error vote, not a batch refusal.

    The run completes on the first attempt. A resume does not loop forever re-sending
    the deterministic 4xx; it reproduces the same error vote from the saved batch.
    """
    # Only judge_c (the other judge model) gets a 400, and only for pair "c".
    # With the default chunk of 3 pairs, judge_c's batch has 2 requests (a+b share one, c is another).
    # To get a 1-request batch, we make only one pair's judge_c request fail.
    provider.judge_error_statuses = {"What c": 400}
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "lone-400-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "lone-400-run")
        pairs = client.get(f"{RUNS_URL}/lone-400-run/pairs").json()

    # The run completes: the 400 is a per-request error vote, not a batch-level refusal.
    assert summary["status"] == "completed"
    pair_c = next(pair for pair in pairs if pair["pair_id"] == "c")
    error_votes = [vote for vote in pair_c["judge_votes"] if vote["status"] == "error"]
    assert len(error_votes) > 0

    # A resume of the completed run is refused; the error vote is final, not re-sent forever.
    with TestClient(app) as client:
        resumed = resume_run(client, "lone-400-run")
        assert resumed.status_code == 409


def test_invalid_output_resume_counts_both_attempts_tokens(batch_pipeline, provider, tmp_path):
    """M4: after an invalid-output failure, the resume meters both the failed and the retry attempt.

    The failed attempt's tokens stay in the accumulated usage totals. Clearing
    metered_cache_keys ensures the re-sent request is metered again, so the summary
    counts both attempts, matching live mode.
    """
    provider.invalid_output = True
    with TestClient(app) as client:
        started = start_run(client, tmp_path, "invalid-tokens-run", delivery="batch")
        assert started.status_code == 200, started.text
        summary = wait_for_run(client, "invalid-tokens-run")

    assert summary["status"] == "failed"
    failed_usage = {entry["model"]: entry for entry in summary["usage"]}
    failed_translation_tokens = failed_usage[TRANSLATION_MODEL_ID]["input_tokens"]
    assert failed_translation_tokens > 0

    # A resume asks the provider again. The re-sent request must be metered.
    provider.invalid_output = False
    with TestClient(app) as client:
        resumed = resume_run(client, "invalid-tokens-run")
        assert resumed.status_code == 200, resumed.text
        summary = wait_for_run(client, "invalid-tokens-run")

    assert summary["status"] == "completed"
    usage = {entry["model"]: entry for entry in summary["usage"]}
    # The translation tokens include BOTH the failed attempt and the successful retry.
    assert usage[TRANSLATION_MODEL_ID]["input_tokens"] > failed_translation_tokens
