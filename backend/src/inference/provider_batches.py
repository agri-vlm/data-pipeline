"""Send the model requests of one run in provider batches and collect their results."""

import asyncio
import hashlib
import json
from collections.abc import Collection, Coroutine, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError, ModelQuotaExceededError, UserError
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, UserPromptPart
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.batch import Batch, BatchRequest, BatchResult, EncodedBatchRequest
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

_QUIET_SECONDS = 0.2
"""A queue goes out when its length did not change for this long. The requests of one wave start together."""

_RETRYABLE_STATUSES = frozenset({408, 409, 429})

_ENDED_BEFORE_STATUSES = frozenset({400, 404, 409})
"""The cancel answers that mean the batch ended before, so there is nothing left to cancel."""

_BATCH_ADAPTER = TypeAdapter(Batch)


def read_saved_batches(
    path: Path,
) -> tuple[list[tuple[Batch, list[str] | None]], tuple[Batch, list[str] | None] | None, bool]:
    """Read the saved batch lines.

    Returns the records from complete lines, the parsed last line when it lacks the trailing
    newline, and whether the last line was partial. A corrupt line gives no record. A missing
    file gives no records. custom_ids is None when the record has no usable custom_ids key.
    """
    records: list[tuple[Batch, list[str] | None]] = []
    partial: tuple[Batch, list[str] | None] | None = None
    last_partial = False
    try:
        with path.open("rb") as file:
            while line := file.readline():
                last_partial = not line.endswith(b"\n")
                try:
                    record = json.loads(line)
                    batch = _BATCH_ADAPTER.validate_python(record["batch"])
                except (ValueError, KeyError, TypeError):
                    continue
                raw_custom_ids = record.get("custom_ids")
                if raw_custom_ids is None:
                    custom_ids = None
                else:
                    try:
                        custom_ids = [str(custom_id) for custom_id in raw_custom_ids]
                    except TypeError:
                        continue
                entry = (batch, custom_ids)
                if last_partial:
                    partial = entry
                else:
                    records.append(entry)
    except FileNotFoundError:
        pass
    return records, partial, last_partial


class BatchInterrupted(Exception):
    """A provider batch gave no answer for a request. The run can be resumed."""


async def check_batch_support(models: Mapping[str, Model]) -> None:
    """Check that every role model can take its requests in a provider batch, before a run starts.

    A dry-run `batch_encode` per model makes the settings the batch API rejects, like `timeout` or
    `openai_background`, fail here instead of mid-run. Raises `UserError`; never falls back to live delivery.
    """
    for role, model in models.items():
        if model.batch_max_requests is None:
            raise UserError(
                f"The model {model.model_name} of the role {role} has no batch API. "
                "Choose live delivery or a model with a batch API."
            )
        request = BatchRequest(
            custom_id="preflight",
            messages=[ModelRequest(parts=[UserPromptPart(content="preflight")])],
            model_request_parameters=ModelRequestParameters(),
        )
        try:
            await model.batch_encode(request)
        except (UserError, NotImplementedError) as error:
            raise UserError(
                f"The model {model.model_name} of the role {role} cannot run in a provider batch: {error}"
            ) from error


@dataclass
class _Request:
    """One model request waiting for its provider batch."""

    model: Model
    encoded: EncodedBatchRequest
    batch_request: BatchRequest


@dataclass(frozen=True)
class _BatchResults:
    """The results of one ended batch, by custom ID, with the batch-level provider status."""

    by_custom_id: dict[str, BatchResult]
    any_succeeded: bool
    provider_status: str | None
    """The raw provider status of the batch, e.g. 'completed' or 'failed', from provider_details."""


class ProviderBatches:
    """The provider batches of one run, saved in its folder so a resume collects them."""

    def __init__(self, path: Path, models: Collection[Model], poll_seconds: float) -> None:
        self._path = path
        self._models = tuple(models)
        self._poll_seconds = poll_seconds
        self._lines: dict[str, Batch] = {}  # custom ID -> newest saved batch that names it
        self._batches: dict[str, Batch] = {}  # every known batch, by ID
        self._ended: set[str] = set()  # batches that ended in this process
        self._queues: dict[str, list[_Request]] = {}  # group -> requests not sent yet
        self._senders: dict[str, asyncio.Task[None]] = {}  # group -> the task that sends the queue
        self._pollers: dict[str, asyncio.Task[_BatchResults]] = {}  # batch ID -> polling task
        self._tasks: set[asyncio.Task[Any]] = set()  # every background task, for close()
        self._halt_future: asyncio.Future[BatchInterrupted] | None = None
        self._cancel_requested = False
        self._needs_newline = False
        self.last_cancel_accepted_any = False
        """Whether the last cancel_pending() call had the provider accept at least one cancel."""
        self._read_lines()

    @property
    def _halt(self) -> asyncio.Future[BatchInterrupted]:
        """The future that holds the run-wide stop or failure, created on first use inside the loop."""
        if self._halt_future is None:
            self._halt_future = asyncio.get_running_loop().create_future()
        return self._halt_future

    async def answer(self, model: Model, encoded: EncodedBatchRequest, request: BatchRequest) -> ModelResponse:
        """Return the decoded response of `encoded`, sending it in a batch when no saved batch names it.

        Raises:
            BatchInterrupted: The run stopped, or a batch gave no answer. The run can be resumed.
        """
        if self._halt.done():
            raise self._halt.result()
        saved = self._lines.get(encoded.custom_id)
        if saved is not None:
            results = await self._wait_results(model, saved)
            result = results.by_custom_id.get(encoded.custom_id)
            if result is not None and result.status == "succeeded":
                return self._decode(model, encoded, request, results)
            if self._halt.done():
                raise self._halt.result()
            if result is not None and result.status == "errored":
                # The saved batch answered with an error. Decode it to classify the error:
                # a deterministic non-retryable 4xx raises through as a judge vote,
                # while a retryable or batch-level failure re-sends the request on this resume.
                try:
                    return self._decode(model, encoded, request, results)
                except BatchInterrupted as interrupted:
                    # A quota error is final: propagate it to fail the run.
                    # Every other BatchInterrupted (retryable, batch-level refusal, no answer)
                    # means the request should be re-sent now, on this resume.
                    if isinstance(interrupted.__cause__, ModelQuotaExceededError):
                        raise
            # The saved batch gave no answer (expired, canceled, missing, or a re-sent error)
            # for this request. Send it again, once in this process.
        sender = self._join(encoded.group, _Request(model, encoded, request))
        await self._wait_task(sender)
        # The sender saved the line right after the create; the newest line of the custom ID wins.
        results = await self._wait_results(model, self._lines[encoded.custom_id])
        return self._decode(model, encoded, request, results)

    def stop(self, *, cancel: bool = False) -> None:
        """Interrupt every local wait and poll at once. Nothing new is sent.

        With `cancel=False` (shutdown) the provider batches keep running and a resume collects them.
        With `cancel=True`, `close()` cancels them at the provider as soon as the run unwinds.
        """
        self._cancel_requested = self._cancel_requested or cancel
        if not self._halt.done():
            self._halt.set_result(
                BatchInterrupted("The run stopped before the provider batch answered. Resume the run to collect it.")
            )

    async def close(self) -> str | None:
        """Wait for the background tasks and, after stop(cancel=True), cancel each saved batch not yet ended.

        Returns the text for summary.error when the provider did not confirm a cancel, else None.
        """
        if self._tasks:
            # A create in progress finishes and saves its line before this returns.
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        if not self._cancel_requested:
            return None
        return await self.cancel_pending()

    async def cancel_pending(self) -> str | None:
        """Cancel every saved batch that has not ended, also on an instance rebuilt for a stopped run.

        A batch that answers `canceling` or already ended keeps its handle, so a resume can still
        collect its finished results. Returns the text for summary.error when a cancel is unconfirmed.
        Sets `last_cancel_accepted_any` when the provider accepted at least one cancel request.
        """
        unconfirmed = False
        self.last_cancel_accepted_any = False
        for batch_id, batch in list(self._batches.items()):
            if batch_id in self._ended:
                continue
            model = self._find_model(batch)
            if model is None:
                unconfirmed = True
                continue
            try:
                updated = await model.batch_cancel(batch)
            except ModelHTTPError as error:
                if error.status_code not in _ENDED_BEFORE_STATUSES:
                    unconfirmed = True
                # A batch that ended before keeps its handle: its results are still collectable.
            except Exception:
                unconfirmed = True
            else:
                # Keep the fresh handle: a canceling batch can still finish and give results.
                self._batches[batch_id] = updated
                if updated.status == "ended":
                    self._ended.add(batch_id)
                self.last_cancel_accepted_any = True
                # Save the updated status so a resume reads the current phase, not the creation time.
                self._save_line(updated, [cid for cid, b in self._lines.items() if b.id == batch_id])
        if unconfirmed:
            return "The provider did not confirm the cancel. Check the batch in the provider dashboard."
        return None

    def _read_lines(self) -> None:
        """Load the saved batches. A crash can leave a partly written last line, which is skipped."""
        records, partial, self._needs_newline = read_saved_batches(self._path)
        entries = records + ([partial] if partial is not None else [])
        for batch, custom_ids in entries:
            if custom_ids is None:
                # A line without custom_ids was skipped by the old reader (KeyError).
                continue
            self._remember(batch, custom_ids)

    def _remember(self, batch: Batch, custom_ids: Sequence[str]) -> None:
        self._batches[batch.id] = batch
        for custom_id in custom_ids:
            self._lines[custom_id] = batch

    def _save_line(self, batch: Batch, custom_ids: Sequence[str]) -> None:
        """Append the batch and its custom IDs right after the create, so no paid batch is lost."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        record = {"batch": _BATCH_ADAPTER.dump_python(batch, mode="json"), "custom_ids": list(custom_ids)}
        with self._path.open("a", encoding="utf-8") as file:
            if self._needs_newline:
                # A crash left a partial last line; separate it from this one.
                file.write("\n")
            file.write(json.dumps(record) + "\n")
        self._needs_newline = False
        self._remember(batch, custom_ids)

    def _join(self, group: str, item: _Request) -> asyncio.Task[None]:
        """Queue the request and return the sender task that will take it."""
        self._queues.setdefault(group, []).append(item)
        sender = self._senders.get(group)
        if sender is None or sender.done():
            sender = self._start(self._send(group))
            self._senders[group] = sender
        return sender

    async def _send(self, group: str) -> None:
        """Wait for the quiet time, take the queue, and create and save its batches chunk by chunk."""
        try:
            while not self._halt.done():
                seen = len(self._queues.get(group, []))
                try:
                    await asyncio.wait_for(asyncio.shield(self._halt), _QUIET_SECONDS)
                except TimeoutError:
                    pass
                if len(self._queues.get(group, [])) == seen:
                    break
            # Take the queue and leave _senders in one step, so a request that joins later starts a new sender.
            queue = self._queues.pop(group, [])
            if self._senders.get(group) is asyncio.current_task():
                del self._senders[group]
            for chunk in self._split(queue):
                if self._halt.done():
                    return
                await self._send_chunk(chunk)
        except Exception as error:
            self._fail("The provider batch could not be sent", error)
            if self._senders.get(group) is asyncio.current_task():
                del self._senders[group]

    def _split(self, queue: list[_Request]) -> list[list[_Request]]:
        """Split a queue into the chunks that fit one provider batch each."""
        chunks: list[list[_Request]] = []
        chunk: list[_Request] = []
        size = 0
        for item in queue:
            model = item.model
            limit = model.batch_max_bytes
            added = model.batch_request_size(item.encoded)
            if chunk and (len(chunk) >= model.batch_max_requests or (limit is not None and size + added > limit)):
                chunks.append(chunk)
                chunk, size = [], 0
            chunk.append(item)
            size += added
        if chunk:
            chunks.append(chunk)
        return chunks

    async def _send_chunk(self, chunk: list[_Request]) -> None:
        model = chunk[0].model
        batch = await model.batch_create([item.encoded for item in chunk])
        self._save_line(batch, [item.encoded.custom_id for item in chunk])
        if not self._halt.done():
            self._start_poller(model, batch)

    def _start_poller(self, model: Model, batch: Batch) -> asyncio.Task[_BatchResults]:
        """Return the polling task of `batch`, starting it when none runs. A finished task keeps its results."""
        task = self._pollers.get(batch.id)
        if task is None:
            task = self._start(self._poll(model, batch))
            self._pollers[batch.id] = task
        return task

    async def _poll(self, model: Model, batch: Batch) -> _BatchResults:
        """Poll one batch until it ended and return its results by custom ID."""
        try:
            while not self._halt.done():
                batch = await model.batch_status(batch)
                if batch.status == "ended":
                    self._batches[batch.id] = batch
                    results = await model.batch_results(batch)
                    self._ended.add(batch.id)
                    # Save the ended status so a resume reads the current phase, not the creation time.
                    self._save_line(batch, [cid for cid, b in self._lines.items() if b.id == batch.id])
                    by_custom_id = {result.custom_id: result for result in results}
                    provider_status = (batch.provider_details or {}).get("status")
                    return _BatchResults(
                        by_custom_id,
                        any(r.status == "succeeded" for r in results),
                        provider_status,
                    )
                try:
                    await asyncio.wait_for(asyncio.shield(self._halt), self._poll_seconds)
                except TimeoutError:
                    continue
            return _BatchResults({}, False, None)
        except Exception as error:
            self._fail("The provider batch could not be checked", error)
            return _BatchResults({}, False, None)

    async def _wait_results(self, model: Model, batch: Batch) -> _BatchResults:
        """Wait for the polling task of `batch` or the halt, and return its results."""
        task = self._start_poller(model, batch)
        await self._wait_task(task)
        return task.result()

    async def _wait_task(self, task: asyncio.Task[Any]) -> None:
        """Wait for a shared task or the halt, whichever comes first. The task is never cancelled."""
        if self._halt.done():
            raise self._halt.result()
        await asyncio.wait({task, self._halt}, return_when=asyncio.FIRST_COMPLETED)
        if self._halt.done():
            raise self._halt.result()

    def _decode(
        self, model: Model, encoded: EncodedBatchRequest, request: BatchRequest, results: _BatchResults
    ) -> ModelResponse:
        """Decode the result of `encoded` once, applying the result rules of a batch this process sent."""
        result = results.by_custom_id.get(encoded.custom_id)
        if result is not None and result.status == "succeeded":
            return model.batch_decode(result, request)
        if result is None or result.status in ("expired", "canceled"):
            raise BatchInterrupted(
                "The provider batch ended without an answer for this request. Resume the run to send it again."
            )
        # An errored result decodes to the error live delivery would raise, which carries its HTTP status.
        try:
            model.batch_decode(result, request)
        except ModelQuotaExceededError as error:
            # Quota exhaustion is final, not retryable: the meter records it and the run fails.
            # Wrap it in BatchInterrupted so a judge panel re-raises it instead of writing an error vote.
            interrupted = BatchInterrupted("The provider account has no credit, or it reached a spend limit.")
            interrupted.__cause__ = error
            raise interrupted from error
        except ModelHTTPError as error:
            if error.status_code in _RETRYABLE_STATUSES or error.status_code >= 500:
                raise BatchInterrupted(
                    f"The provider batch failed with HTTP {error.status_code}. Resume the run to send it again."
                ) from error
            # A non-retryable 4xx is a per-request error, not a batch-level refusal, unless:
            # - the batch itself failed at the provider (e.g. its input file failed validation), or
            # - every request of a multi-request batch failed (a batch-level refusal).
            # A lone request that failed is a per-request error, which becomes a judge error vote.
            batch_refused = results.provider_status == "failed" or (
                not results.any_succeeded and len(results.by_custom_id) > 1
            )
            if batch_refused:
                raise BatchInterrupted(
                    f"The provider refused the whole batch with HTTP {error.status_code}. Resume the run or change it."
                ) from error
            raise
        except ModelAPIError as error:
            batch_refused = results.provider_status == "failed" or (
                not results.any_succeeded and len(results.by_custom_id) > 1
            )
            if batch_refused:
                raise BatchInterrupted(
                    "The provider refused the whole batch. Resume the run or change the request."
                ) from error
            raise
        raise BatchInterrupted("The provider batch gave no answer for this request. Resume the run to send it again.")

    def _fail(self, message: str, cause: Exception) -> None:
        """Hold the run-wide failure in the halt future, so every waiting request raises it."""
        if not self._halt.done():
            error = BatchInterrupted(f"{message} ({type(cause).__name__}). Resume the run to try again.")
            error.__cause__ = cause
            self._halt.set_result(error)

    def _find_model(self, batch: Batch) -> Model | None:
        """Find the run model that reaches `batch`, by its provider and model name, or None when none matches."""
        for model in self._models:
            if model.system == batch.provider_name and model.model_name == batch.model_name:
                return model
        return None

    def _start[T](self, coroutine: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task


class BatchedModel(WrapperModel):
    """A model that sends every request through the provider batches of its run."""

    def __init__(self, wrapped: Model, role: str, batches: ProviderBatches) -> None:
        super().__init__(wrapped)
        self._role = role
        self._batches = batches

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        request = BatchRequest(
            custom_id="",
            messages=messages,
            model_settings=model_settings,
            model_request_parameters=model_request_parameters,
        )
        try:
            encoded = await self.wrapped.batch_encode(request)
        except UserError as error:
            # A request the batch API cannot take must stop the run, not become a judge vote.
            raise BatchInterrupted(f"The request cannot be sent in a provider batch: {error}") from error
        # The role is in the ID because two judge roles can use one model with the same prompt.
        custom_id = hashlib.sha256(f"{self._role}\n{encoded.body}".encode()).hexdigest()
        request.custom_id = custom_id
        return await self._batches.answer(self.wrapped, replace(encoded, custom_id=custom_id), request)
