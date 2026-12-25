"""Pays for each identical model call once, by keeping every response on disk."""

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

from pydantic import TypeAdapter
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings, merge_model_settings

_PARAMETERS_ADAPTER = TypeAdapter(ModelRequestParameters)


@dataclass(frozen=True)
class StoredResponse:
    """A response of a paid call, with the latency of that call."""

    response: ModelResponse
    latency_seconds: float


class ResponseStore:
    """Append-only JSONL file of model responses by key, for the asyncio tasks of one process."""

    def __init__(self, path: Path) -> None:
        self._path = path
        content = path.read_bytes() if path.exists() else b""
        self._records: dict[str, dict[str, Any]] = {}
        for line in content.split(b"\n"):
            try:
                record = json.loads(line)
            except ValueError:
                # A crash can leave a partly written line. Its call is paid again.
                continue
            self._records[record["key"]] = record
        self._needs_newline = bool(content) and not content.endswith(b"\n")
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def lock(self, key: str) -> asyncio.Lock:
        """Returns the lock that every caller of `key` shares while one of them holds or awaits it."""
        return self._locks.setdefault(key, asyncio.Lock())

    def get(self, key: str) -> StoredResponse | None:
        record = self._records.get(key)
        if record is None:
            return None
        # A new object on each read, because an agent run writes to the response it receives.
        response = ModelMessagesTypeAdapter.validate_python([record["response"]])[0]
        return StoredResponse(response, record["latency_seconds"])

    def put(self, key: str, stored: StoredResponse) -> None:
        record = {
            "key": key,
            "latency_seconds": stored.latency_seconds,
            "response": ModelMessagesTypeAdapter.dump_python([stored.response], mode="json")[0],
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as file:
            file.write(("\n" if self._needs_newline else "") + json.dumps(record) + "\n")
        self._needs_newline = False
        self._records[key] = record


@dataclass(frozen=True)
class RecordedCall:
    """One call of a `CachedModel`; a cache hit keeps the tokens and latency of the paid call."""

    key: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_seconds: float
    was_cached: bool


class CachedModel(WrapperModel):
    """A model that answers a repeated `request` from the store and logs every call in `calls`.

    Models with different `replicate` values never share a response, so equal judges can vote independently.
    Streamed requests pass through unstored.
    """

    def __init__(self, wrapped: Model, store: ResponseStore, *, replicate: str = "") -> None:
        super().__init__(wrapped)
        self._store = store
        self._replicate = replicate
        self.calls: list[RecordedCall] = []

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        key = self._build_key(messages, model_settings, model_request_parameters)
        async with self._store.lock(key):
            stored = self._store.get(key)
            was_cached = stored is not None
            if stored is None:
                started = time.perf_counter()
                response = await super().request(messages, model_settings, model_request_parameters)
                stored = StoredResponse(response, time.perf_counter() - started)
                self._store.put(key, stored)
        usage = stored.response.usage
        self.calls.append(
            RecordedCall(
                key=key,
                model=self.model_name,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                latency_seconds=stored.latency_seconds,
                was_cached=was_cached,
            )
        )
        return stored.response

    def _build_key(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> str:
        parameters = _PARAMETERS_ADAPTER.dump_python(model_request_parameters, mode="json")
        # A set has no stable order between processes.
        for name in ("revealed_tool_names", "introduced_tool_names", "deferred_capability_ids"):
            parameters[name] = sorted(parameters[name])
        for part in parameters.get("instruction_parts") or []:
            part.pop("timestamp", None)
        call = {
            "provider": self.system,
            "model": self.model_name,
            "settings": merge_model_settings(self.settings, model_settings),
            "parameters": parameters,
            "messages": [self._strip_run_values(message) for message in self._dump_messages(messages)],
            "replicate": self._replicate,
        }
        return hashlib.sha256(json.dumps(call, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _dump_messages(messages: list[ModelMessage]) -> list[dict[str, Any]]:
        return ModelMessagesTypeAdapter.dump_python(messages, mode="json")

    @staticmethod
    def _strip_run_values(message: dict[str, Any]) -> dict[str, Any]:
        # Only what the provider reads: the message level also holds timestamps and run and conversation IDs.
        parts = [
            {name: value for name, value in part.items() if name not in ("timestamp", "tool_call_id")}
            for part in message["parts"]
        ]
        return {"kind": message["kind"], "instructions": message.get("instructions"), "parts": parts}
