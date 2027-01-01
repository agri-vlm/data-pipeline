"""Pays for each identical model call once, by keeping every response on disk."""

import asyncio
import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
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
    """A response of a paid call, with the latency of that call and the configured model name."""

    response: ModelResponse
    latency_seconds: float
    model_name: str
    """The configured model name, which can differ from the provider's dated response model name."""


class ResponseStore:
    """Append-only JSONL file of model responses by key, for the asyncio tasks of one process."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._needs_newline = False
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        # An empty filename gives SQLite a temporary database that can spill to disk.
        self._index = sqlite3.connect("")
        try:
            self._index.execute("CREATE TABLE offsets (key TEXT PRIMARY KEY, position INTEGER) WITHOUT ROWID")
            if path.exists():
                self._index_responses()
        except BaseException:
            self.close()
            raise

    def _index_responses(self) -> None:
        with self._path.open("rb") as file:
            while line := file.readline():
                self._needs_newline = not line.endswith(b"\n")
                try:
                    key = json.loads(line)["key"]
                except ValueError:
                    # A crash can leave a partly written line. Its call is paid again.
                    continue
                self._index_offset(key, file.tell() - len(line))

    def _index_offset(self, key: str, position: int) -> None:
        self._index.execute("INSERT OR REPLACE INTO offsets VALUES (?, ?)", (key, position))

    def close(self) -> None:
        """Release the temporary index. The JSONL file keeps the paid responses."""
        self._index.close()

    def lock(self, key: str) -> asyncio.Lock:
        """Returns the lock that every caller of `key` shares while one of them holds or awaits it."""
        return self._locks.setdefault(key, asyncio.Lock())

    def get(self, key: str) -> StoredResponse | None:
        row = self._index.execute("SELECT position FROM offsets WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        with self._path.open("rb") as file:
            file.seek(row[0])
            record = json.loads(file.readline())
        if record["key"] != key:
            raise ValueError(f"Response cache changed during the run: {self._path}")
        response = ModelMessagesTypeAdapter.validate_python([record["response"]])[0]
        # Older cache rows lack the configured model name; fall back to the response model name.
        model_name = record.get("model_name", response.model_name)
        return StoredResponse(response, record["latency_seconds"], model_name)

    def put(self, key: str, stored: StoredResponse) -> None:
        record = {
            "key": key,
            "latency_seconds": stored.latency_seconds,
            "model_name": stored.model_name,
            "response": ModelMessagesTypeAdapter.dump_python([stored.response], mode="json")[0],
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("ab") as file:
            if self._needs_newline:
                file.write(b"\n")
            position = file.tell()
            file.write(json.dumps(record).encode() + b"\n")
        self._needs_newline = False
        self._index_offset(key, position)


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

    The optional `meter` callback runs on every response this model returns, cache hit or miss.
    It lets the run meter the usage of a cached response after a resume, closing the crash
    window between the cache write and the checkpoint save.
    """

    def __init__(
        self,
        wrapped: Model,
        store: ResponseStore,
        *,
        replicate: str = "",
        meter: Callable[[str, ModelResponse], None] | None = None,
    ) -> None:
        super().__init__(wrapped)
        self._store = store
        self._replicate = replicate
        self._meter = meter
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
                # Record the configured model name: the provider can answer with a dated name.
                stored = StoredResponse(response, time.perf_counter() - started, self.model_name)
                self._store.put(key, stored)
        if self._meter is not None:
            self._meter(key, stored.response)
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
        serialized = ModelMessagesTypeAdapter.dump_python(messages, mode="json")
        call = {
            "provider": self.system,
            "model": self.model_name,
            "settings": merge_model_settings(self.settings, model_settings),
            "parameters": parameters,
            "messages": [self._strip_run_values(message) for message in serialized],
            "replicate": self._replicate,
        }
        return hashlib.sha256(json.dumps(call, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _strip_run_values(message: dict[str, Any]) -> dict[str, Any]:
        # Only what the provider reads: the message level also holds timestamps and run and conversation IDs.
        parts = [
            {name: value for name, value in part.items() if name not in ("timestamp", "tool_call_id")}
            for part in message["parts"]
        ]
        return {"kind": message["kind"], "instructions": message.get("instructions"), "parts": parts}
