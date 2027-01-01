"""What the run summary and a cancel take from each kind of saved batch row."""

import asyncio
import json
from dataclasses import replace

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from src.inference.provider_batches import ProviderBatches
from src.runs.checkpoints import Checkpoints


class CancelModel(FunctionModel):
    """A model that records its cancels."""

    async def batch_cancel(self, batch):
        self.cancel_calls.append(batch.id)
        return replace(batch, status="canceling")


def row(batch_id: str, status: str = "in_progress", **fields) -> str:
    batch = {
        "id": batch_id,
        "model_name": "luna",
        "provider_name": "function",
        "group": "g",
        "status": status,
        "created_at": "2026-01-01T00:00:00Z",
        "request_count": 1,
    }
    return json.dumps({"batch": batch, **fields})


def save_run(tmp_path, ledger: str, mode: str = "dry_run"):
    """Save a running batch run with this ledger and return its checkpoints and ledger path."""
    identity = {"run_id": "run-a", "selection_id": "s", "mode": mode, "processing_size": 1, "delivery": "batch"}
    checkpoint = {
        "request": {**identity, "auto_repair": False},
        "summary": {**identity, "total_pairs": 1, "policy_version": None, "status": "running"},
        "dataset_id": "d",
        "source": "pairs.parquet",
        "pair_ids": ["p"],
    }
    path = tmp_path / mode / "run-a" / "provider-batches.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(ledger, encoding="utf-8")
    (tmp_path / "run-a.json").write_text(json.dumps(checkpoint), encoding="utf-8")
    return Checkpoints(tmp_path), path


GOOD = row("one", custom_ids=["a"])


@pytest.mark.parametrize(
    ("ledger", "pending", "cancelled"),
    [
        (GOOD + "\n", 1, ["one"]),
        ("garbage\n" + GOOD + "\n", 1, ["one"]),
        (GOOD + "\n" + row("two", custom_ids=["b"])[:40], 1, ["one"]),
        # A complete last row without its newline: the cancel uses it, the summary waits for the newline.
        (GOOD + "\n" + row("two", custom_ids=["b"]), 1, ["one", "two"]),
        # A row without custom IDs: the summary counts the batch, the cancel does not know it.
        (GOOD + "\n" + row("two") + "\n", 2, ["one"]),
        (GOOD + "\n" + row("two", custom_ids=None) + "\n", 2, ["one"]),
    ],
    ids=["complete", "corrupt-first", "torn-last", "no-newline", "no-custom-ids", "null-custom-ids"],
)
def test_each_reader_keeps_its_own_rule_for_an_odd_row(tmp_path, ledger, pending, cancelled):
    checkpoints, path = save_run(tmp_path, ledger)
    model = CancelModel(lambda messages, info: ModelResponse(parts=[TextPart("Đạt")]), model_name="luna")
    model.cancel_calls = []

    assert checkpoints.load("run-a").summary.pending_batches.count == pending
    assert asyncio.run(ProviderBatches(path, [model], poll_seconds=0.01).cancel_pending()) is None
    assert model.cancel_calls == cancelled


def test_a_row_saved_after_a_torn_row_stays_readable(tmp_path):
    """The next row must start on its own line, or the handle of a paid batch is lost."""
    checkpoints, path = save_run(tmp_path, GOOD + "\n" + row("two", custom_ids=["b"])[:40])
    model = CancelModel(lambda messages, info: ModelResponse(parts=[TextPart("Đạt")]), model_name="luna")
    model.cancel_calls = []

    asyncio.run(ProviderBatches(path, [model], poll_seconds=0.01).cancel_pending())

    assert checkpoints.load("run-a").summary.pending_batches.phase == "canceling"


def test_the_last_row_of_a_batch_wins_also_without_its_newline(tmp_path):
    ended = row("one", "ended", custom_ids=["a"])
    _, path = save_run(tmp_path, GOOD + "\n" + ended)

    assert ProviderBatches(path, [], poll_seconds=0.01)._batches["one"].status == "ended"


def test_the_ledger_of_a_production_run_is_read_from_its_own_folder(tmp_path):
    checkpoints, _ = save_run(tmp_path, GOOD + "\n", mode="production")

    assert checkpoints.load("run-a").summary.pending_batches.count == 1
