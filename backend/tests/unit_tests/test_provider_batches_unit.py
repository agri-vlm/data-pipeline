"""Unit tests for the batch pre-flight check and the cancel of saved batches."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from pydantic import TypeAdapter
from pydantic_ai.exceptions import ModelHTTPError, UserError
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.batch import Batch
from pydantic_ai.models.function import FunctionModel

from src.inference.provider_batches import ProviderBatches, check_batch_support

_BATCH_ADAPTER = TypeAdapter(Batch)


def build_model(name: str = "luna") -> FunctionModel:
    return FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart("Đạt")]), model_name=name)


class NoBatchModel(FunctionModel):
    @property
    def batch_max_requests(self) -> int | None:
        return None


class RefusingModel(FunctionModel):
    """A model whose batch API refuses a setting, like OpenAI refuses `timeout`."""

    async def batch_encode(self, request):
        raise UserError("The OpenAI Batch API does not support per-request `timeout`.")


class CancelModel(FunctionModel):
    """A model that records its cancels and answers them on demand."""

    async def batch_cancel(self, batch):
        self.cancel_calls.append(batch.id)
        if self.cancel_error is not None:
            raise self.cancel_error
        return replace(batch, status="canceling")


def build_cancel_model(error: Exception | None = None) -> CancelModel:
    model = CancelModel(lambda messages, info: ModelResponse(parts=[TextPart("Đạt")]), model_name="luna")
    model.cancel_calls = []
    model.cancel_error = error
    return model


def saved_batch(batch_id: str = "batch_1", status: str = "in_progress") -> Batch:
    return Batch(
        id=batch_id,
        model_name="luna",
        provider_name="function",
        group="g",
        status=status,
        created_at=datetime.now(UTC),
        request_count=1,
    )


def write_ledger(path, *batches: Batch) -> None:
    lines = [
        json.dumps({"batch": _BATCH_ADAPTER.dump_python(batch, mode="json"), "custom_ids": [f"id-{batch.id}"]})
        for batch in batches
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_check_batch_support_refuses_a_model_without_a_batch_api():
    model = NoBatchModel(lambda messages, info: ModelResponse(parts=[TextPart("Đạt")]), model_name="luna")
    with pytest.raises(UserError, match="no batch API"):
        asyncio.run(check_batch_support({"translation": model}))


def test_check_batch_support_refuses_settings_the_batch_api_rejects():
    model = RefusingModel(lambda messages, info: ModelResponse(parts=[TextPart("Đạt")]), model_name="luna")
    with pytest.raises(UserError, match="role judge_a.*cannot run in a provider batch"):
        asyncio.run(check_batch_support({"judge_a": model}))


def test_check_batch_support_accepts_a_model_whose_dry_run_encode_passes():
    asyncio.run(check_batch_support({"translation": build_model()}))


def test_cancel_pending_on_a_rebuilt_instance_cancels_the_saved_batch(tmp_path):
    path = tmp_path / "provider-batches.jsonl"
    write_ledger(path, saved_batch())
    model = build_cancel_model()
    batches = ProviderBatches(path, [model], poll_seconds=0.01)

    assert asyncio.run(batches.cancel_pending()) is None
    assert model.cancel_calls == ["batch_1"]
    # The fresh `canceling` handle stays, so a resume can still collect the finished results.
    assert batches._batches["batch_1"].status == "canceling"


def test_cancel_pending_keeps_the_handle_of_a_batch_that_ended_before(tmp_path):
    path = tmp_path / "provider-batches.jsonl"
    write_ledger(path, saved_batch())
    error = ModelHTTPError(status_code=409, model_name="luna", body={"error": "already ended"})
    model = build_cancel_model(error)
    batches = ProviderBatches(path, [model], poll_seconds=0.01)

    assert asyncio.run(batches.cancel_pending()) is None
    assert "batch_1" in batches._batches


def test_cancel_pending_reports_a_cancel_the_provider_did_not_confirm(tmp_path):
    path = tmp_path / "provider-batches.jsonl"
    write_ledger(path, saved_batch())
    error = ModelHTTPError(status_code=500, model_name="luna", body={"error": "boom"})
    model = build_cancel_model(error)
    batches = ProviderBatches(path, [model], poll_seconds=0.01)

    assert "did not confirm" in asyncio.run(batches.cancel_pending())


def test_stop_without_cancel_keeps_the_provider_batches(tmp_path):
    path = tmp_path / "provider-batches.jsonl"
    write_ledger(path, saved_batch())
    model = build_cancel_model()
    batches = ProviderBatches(path, [model], poll_seconds=0.01)

    async def stop_and_close():
        batches.stop(cancel=False)
        return await batches.close()

    assert asyncio.run(stop_and_close()) is None
    assert model.cancel_calls == []


def test_stop_with_cancel_cancels_the_provider_batches_at_close(tmp_path):
    path = tmp_path / "provider-batches.jsonl"
    write_ledger(path, saved_batch())
    model = build_cancel_model()
    batches = ProviderBatches(path, [model], poll_seconds=0.01)

    async def stop_and_close():
        batches.stop(cancel=True)
        return await batches.close()

    assert asyncio.run(stop_and_close()) is None
    assert model.cancel_calls == ["batch_1"]
