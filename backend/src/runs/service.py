"""Run translation and validation in resumable chunks."""

import asyncio
import json
from collections import Counter
from contextlib import closing, nullcontext
from datetime import UTC, datetime
from typing import TextIO

from pydantic_ai.exceptions import ModelQuotaExceededError, UnexpectedModelBehavior, UserError
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse
from pydantic_ai.models import Model

from src.app_config import PipelineConfig
from src.datasets.service import DatasetService
from src.datasets.store import DatasetConflict
from src.inference.cached_model import CachedModel, ResponseStore
from src.inference.metered_model import MeteredModel
from src.inference.provider_batches import BatchedModel, BatchInterrupted, ProviderBatches, check_batch_support
from src.reviews.service import ReviewService
from src.runs.checkpoints import Checkpoints
from src.runs.policy import ActivePolicy
from src.runs.schema import RunCheckpoint, RunRequest, RunSummary
from src.runs.store import RunConflict, RunStore
from src.translation.schema import TranslationRequest
from src.translation.service import TranslationService
from src.translation.translator import Translator
from src.validation.schema import PairVerdict, ValidationRequest
from src.validation.service import ValidationService


class RunService:
    def __init__(
        self,
        config: PipelineConfig,
        models: dict[str, Model],
        datasets: DatasetService,
        policy: ActivePolicy | None,
        checkpoints: Checkpoints,
        reviews: ReviewService | None = None,
    ):
        self._config = config
        self._models = models
        self._datasets = datasets
        self._policy = policy
        self._checkpoints = checkpoints
        self._reviews = reviews
        self._starting: set[str] = set()
        self._tasks: dict[str, asyncio.Task] = {}
        self._cancelled: set[str] = set()
        self._batches: dict[str, ProviderBatches] = {}

    async def start(self, run_id: str, request: RunRequest | None = None) -> RunSummary:
        lock = self._checkpoints.acquire(run_id)
        # The start awaits before its task exists. A settings save must already see the run.
        self._starting.add(run_id)
        try:
            version = self._policy.version if self._policy else None
            checkpoint = self._checkpoints.load(run_id)
            if request is not None:
                if checkpoint:
                    raise RunConflict("Run ID already exists")
                if request.mode == "production" and not self._policy:
                    raise RunConflict("Production requires a verified policy")
                selection = self._datasets.get_selection(request.selection_id)
                summary = RunSummary(
                    run_id=run_id,
                    selection_id=request.selection_id,
                    mode=request.mode,
                    started_at=datetime.now(UTC),
                    dataset_id=selection.dataset_id,
                    total_pairs=len(selection.pair_ids),
                    processing_size=request.processing_size,
                    policy_version=version,
                    usage=[],
                    delivery=request.delivery,
                )
                checkpoint = RunCheckpoint(
                    request=request,
                    summary=summary,
                    dataset_id=selection.dataset_id,
                    source=selection.source,
                    pair_ids=selection.pair_ids,
                )
            elif checkpoint is None:
                raise KeyError(run_id)
            elif checkpoint.summary.status == "completed":
                raise RunConflict("Run already completed")
            elif checkpoint.summary.policy_version != version or (
                checkpoint.request.mode == "production" and not self._policy
            ):
                raise RunConflict("Run policy is no longer active")
            else:
                selection = self._datasets.get_selection(checkpoint.request.selection_id)
                if selection.dataset_id != checkpoint.dataset_id or selection.pair_ids != checkpoint.pair_ids:
                    raise RunConflict("Selection changed after the run started")
                checkpoint.source = selection.source
            if checkpoint.request.delivery == "batch":
                await self._check_batch_models()
            checkpoint.summary.status = "running"
            checkpoint.summary.error = None
            # Keep the checkpoint's automated counts independent of human decisions.
            response = checkpoint.summary.model_copy(deep=True)
            if self._reviews and response.counts_by_status.get("pending"):
                await asyncio.to_thread(self._reviews.apply_counts, [response])
            # The dataset lock can wait for a delete, so it must not block the event loop.
            await asyncio.to_thread(self._save_with_selection, checkpoint)
            if checkpoint.request.delivery == "batch":
                # Built before the task exists, so a cancel before the first request still finds the saved batches.
                self._open_batch_run(checkpoint)
            self._tasks[run_id] = asyncio.create_task(self._execute(checkpoint, lock))
            return response
        except BaseException:
            lock.close()
            self._batches.pop(run_id, None)
            raise
        finally:
            self._starting.discard(run_id)

    def _save_with_selection(self, checkpoint: RunCheckpoint) -> None:
        """Save the checkpoint only while its dataset exists, so a delete always sees the reference."""
        with self._datasets.store.lock():
            try:
                self._datasets.get_selection(checkpoint.request.selection_id)
            except (ValueError, DatasetConflict) as error:
                raise RunConflict("The selection changed or was deleted before the run started.") from error
            self._checkpoints.save(checkpoint)

    async def _check_batch_models(self) -> None:
        """Refuse a batch run when a role model cannot take provider batches, before any request is sent."""
        roles = ["translation"]
        if self._config.validation:
            roles.extend(self._config.validation.judge_roles)
        models = {role: self._models[role] for role in roles if role in self._models}
        try:
            await check_batch_support(models)
        except UserError as error:
            raise RunConflict(str(error)) from error

    def _open_batch_run(self, checkpoint: RunCheckpoint) -> None:
        """Build the provider batches of a batch run under its run folder, before its task starts."""
        run_id = checkpoint.request.run_id
        folder = self._checkpoints.root / checkpoint.request.mode / run_id
        self._batches[run_id] = ProviderBatches(
            folder / "provider-batches.jsonl", self._models.values(), self._config.provider_batches.poll_seconds
        )

    def _delete_batch_files(self, checkpoint: RunCheckpoint) -> None:
        """Delete the batch files after an invalid model output, so a resume asks again instead of reading it.

        Also clears the metered cache keys, so the re-sent request is metered again. The accumulated
        usage totals stay, so the summary counts both the failed attempt and the successful retry.
        """
        folder = self._checkpoints.root / checkpoint.request.mode / checkpoint.request.run_id
        for name in ("provider-batches.jsonl", "responses.jsonl"):
            (folder / name).unlink(missing_ok=True)
        checkpoint.metered_cache_keys.clear()

    async def _execute(self, checkpoint: RunCheckpoint, lock: TextIO) -> None:
        summary = checkpoint.summary
        run_id = summary.run_id
        with lock:
            delete_files = False
            try:
                await self._process(checkpoint)
            except Exception as error:
                if isinstance(error, BatchInterrupted) and run_id in self._cancelled:
                    summary.status = "cancelled"
                else:
                    summary.status = "failed"
                    summary.error = self._describe_error(error)
                    # Only an invalid output would be read back from the saved files on a resume.
                    delete_files = checkpoint.request.delivery == "batch" and isinstance(error, UnexpectedModelBehavior)
            finally:
                try:
                    batches = self._batches.get(run_id)
                    if batches is not None:
                        # The run lock and the active run list cover the cancel until this returns.
                        cancel_error = await batches.close()
                        if cancel_error is not None and summary.status == "cancelled":
                            summary.error = cancel_error
                    if delete_files:
                        self._delete_batch_files(checkpoint)
                    self._checkpoints.save(checkpoint)
                finally:
                    # No await between the discard and the pop: a cancel during close() must not outlive the run.
                    self._cancelled.discard(run_id)
                    self._batches.pop(run_id, None)
                    self._tasks.pop(run_id)

    @staticmethod
    def _describe_error(error: Exception) -> str:
        """Describe the user-facing error text of a failed run, without secrets or provider bodies."""
        if isinstance(error, ModelQuotaExceededError) or isinstance(error.__cause__, ModelQuotaExceededError):
            return "The provider account has no credit, or it reached a spend limit."
        return str(error) if isinstance(error, (RunConflict, BatchInterrupted)) else type(error).__name__

    async def _process(self, checkpoint: RunCheckpoint) -> None:
        config = self._config
        request = checkpoint.request
        summary = checkpoint.summary
        if not (config.translation and config.validation and config.translation_rules and config.glossary):
            raise RunConflict("Missing pipeline settings")
        if "translation" not in self._models:
            raise RunConflict("Missing translation model")
        together = request.delivery == "batch"
        if together:
            self._reconstruct_usage(checkpoint)
        runs = RunStore(self._checkpoints.root / request.mode, config.glossary, self._policy)
        settings = config.translation.model_copy(update={"source": checkpoint.source})
        folder = self._checkpoints.root / request.mode / request.run_id
        store_context = closing(ResponseStore(folder / "responses.jsonl")) if together else nullcontext(None)
        with store_context as store:
            models = self._wrap_models(checkpoint, self._batches.get(request.run_id), store)
            translation = TranslationService(Translator(models["translation"], settings), runs, together=together)
            validation = ValidationService.build(
                config.validation, config.translation_rules, models, runs, translation, together=together
            )
            if validation is None:
                raise RunConflict("Missing judge models")
            if self._reviews and summary.counts_by_status.get("pending"):
                await asyncio.to_thread(
                    self._reviews.enqueue, summary, self._checkpoints.read_checkpointed_verdicts(summary)
                )
            while summary.validated < summary.total_pairs:
                if request.run_id in self._cancelled:
                    summary.status = "cancelled"
                    return
                chunk = checkpoint.pair_ids[summary.validated : summary.validated + request.processing_size]
                batch = TranslationRequest(run_id=request.run_id, batch_id=request.selection_id, pair_ids=chunk)
                await translation.translate(batch)
                summary.translated = summary.validated + len(chunk)
                self._checkpoints.save(checkpoint)
                result = await validation.validate(
                    ValidationRequest(**batch.model_dump(exclude_none=True), auto_repair=request.auto_repair)
                )
                summary.validated = summary.translated
                counts = Counter(summary.counts_by_status)
                counts.update(result.counts_by_status)
                summary.counts_by_status = dict(counts)
                self._checkpoints.save(checkpoint)
                if self._reviews and result.counts_by_status.get("pending"):
                    await asyncio.to_thread(self._reviews.enqueue, summary, result.verdicts)
        summary.status = "completed"

    def list_runs(self) -> list[RunSummary]:
        summaries = self._checkpoints.list_runs()
        if self._reviews:
            self._reviews.apply_counts(summaries)
        return summaries

    def get_run(self, run_id: str) -> RunSummary | None:
        summary = self._checkpoints.get_summary(run_id)
        if summary is None:
            return None
        if self._reviews:
            self._reviews.apply_counts([summary])
        return summary

    def list_pairs(self, run_id: str) -> list[PairVerdict]:
        # Decision overlay requires raw automated counts; adjusted counts can remove pending.
        summary = self._checkpoints.get_summary(run_id)
        if summary is None:
            raise KeyError(run_id)
        pairs = self._checkpoints.read_pairs(summary)
        if self._reviews:
            return self._reviews.apply_decisions(summary, pairs)
        return pairs

    def active_run_ids(self) -> list[str]:
        """The IDs of the runs that this worker starts or executes."""
        return [*self._starting, *self._tasks]

    def _wrap_models(
        self, checkpoint: RunCheckpoint, batches: ProviderBatches | None, store: ResponseStore | None
    ) -> dict[str, Model]:
        """Wrap each role model: meter the tokens at the price, and cache and batch them for batch delivery."""
        summary = checkpoint.summary
        ratio = self._config.provider_batches.price_ratio if batches is not None else 1.0
        prices = self._config.effective_prices
        names = {role: config.model for role, config in self._config.models.items()}
        models = {}
        for role, model in self._models.items():
            price = prices.get(names.get(role))
            if price is not None and batches is not None:
                price = price.for_batch(ratio)
            if batches is not None and store is not None:
                metered = MeteredModel(model, summary.usage, price)
                # The cache meters every response it returns, so a resume accounts the usage
                # of a response cached before a crash, without counting it twice.
                metered_keys = checkpoint.metered_cache_keys.setdefault(model.model_name, set())

                def meter(
                    key: str,
                    response: ModelResponse,
                    _m: MeteredModel = metered,
                    _k: set[str] = metered_keys,
                ) -> None:
                    _m.meter_cached(key, response, _k)

                model = CachedModel(
                    BatchedModel(metered, role, batches),
                    store,
                    replicate=role,
                    meter=meter,
                )
            elif summary.usage is not None:
                model = MeteredModel(model, summary.usage, price)
            # No else: a run without token counts stays unmetered, so no total would be wrong.
            models[role] = model
        return models

    def _reconstruct_usage(self, checkpoint: RunCheckpoint) -> None:
        """Meter the cached responses that a crash left out of the checkpoint.

        A hard kill can happen after a response is cached in `responses.jsonl` but before the
        checkpoint save. When the JSONL row of that response exists too, a resume never calls
        the model, so the cache-hit metering never runs. This scan closes that window: every
        cached response whose key the checkpoint does not know yet is metered here, once.

        The meter lookup uses the configured model name recorded with the response, because the
        provider can answer with a dated model name that differs from the configured one.
        """
        summary = checkpoint.summary
        if summary.usage is None:
            return
        folder = self._checkpoints.root / checkpoint.request.mode / checkpoint.request.run_id
        path = folder / "responses.jsonl"
        if not path.exists():
            return
        ratio = self._config.provider_batches.price_ratio
        prices = self._config.effective_prices
        names = {role: config.model for role, config in self._config.models.items()}
        meters: dict[str, MeteredModel] = {}
        for role, model in self._models.items():
            price = prices.get(names.get(role))
            if price is not None:
                price = price.for_batch(ratio)
            meters.setdefault(model.model_name, MeteredModel(model, summary.usage, price))
        with path.open("rb") as file:
            while line := file.readline():
                if not line.endswith(b"\n"):
                    continue
                try:
                    record = json.loads(line)
                    key = record["key"]
                    response = ModelMessagesTypeAdapter.validate_python([record["response"]])[0]
                except (ValueError, KeyError, TypeError):
                    continue
                # The configured model name, recorded with the response, keys the meter. Older
                # cache rows lack it; fall back to the response model name.
                model_name = record.get("model_name", response.model_name)
                meter = meters.get(model_name)
                if meter is None:
                    continue
                metered_keys = checkpoint.metered_cache_keys.setdefault(model_name, set())
                meter.meter_cached(key, response, metered_keys)

    async def cancel(self, run_id: str) -> RunSummary:
        task = self._tasks.get(run_id)
        if task:
            self._cancelled.add(run_id)
            batches = self._batches.get(run_id)
            if batches is not None:
                batches.stop(cancel=True)
            await asyncio.shield(task)
        else:
            await self._cancel_stopped_run(run_id)
        summary = self._checkpoints.get_summary(run_id)
        if summary is None:
            raise KeyError(run_id)
        if summary.status == "running":
            raise RunConflict("Run belongs to another worker")
        if self._reviews and summary.counts_by_status.get("pending"):
            await asyncio.to_thread(self._reviews.apply_counts, [summary])
        return summary

    async def _cancel_stopped_run(self, run_id: str) -> None:
        """Cancel the saved provider batches of a run that has no live task in this worker.

        Acquires the run lock, so a run active in another worker raises RunConflict. A batch
        that answers `canceling` keeps its handle, so a resume can still collect its results.
        When the provider did not confirm every cancel, the run stays failed with the error
        text, so a second cancel retries the unconfirmed batches. When every saved batch had
        already ended, the status does not change: there was nothing left to cancel.
        """
        checkpoint = self._checkpoints.load(run_id)
        if checkpoint is None:
            raise KeyError(run_id)
        if checkpoint.request.delivery != "batch":
            return
        if checkpoint.summary.status in ("completed", "cancelled"):
            return
        folder = self._checkpoints.root / checkpoint.request.mode / run_id
        if not (folder / "provider-batches.jsonl").exists():
            return
        lock = self._checkpoints.acquire(run_id)
        try:
            # Re-load under the lock: the state may have changed since the first read.
            checkpoint = self._checkpoints.load(run_id)
            if checkpoint is None or checkpoint.summary.status in ("completed", "cancelled"):
                return
            batches = ProviderBatches(
                folder / "provider-batches.jsonl", self._models.values(), self._config.provider_batches.poll_seconds
            )
            error = await batches.cancel_pending()
            if error is not None:
                # The provider did not confirm every cancel. Keep the run failed with the error
                # text, so a second cancel retries the unconfirmed batches.
                checkpoint.summary.status = "failed"
                checkpoint.summary.error = error
            elif batches.last_cancel_accepted_any:
                # Every cancel was confirmed and at least one batch was cancelled. A clean
                # cancel clears any stale error text from an earlier failure.
                checkpoint.summary.status = "cancelled"
                checkpoint.summary.error = None
            # Else: every saved batch had already ended. There was nothing to cancel, so the
            # status and error stay as they are.
            self._checkpoints.save(checkpoint)
        finally:
            lock.close()

    async def close(self) -> None:
        """Stop the local polling of every active run without cancelling its provider batches.

        Unlike cancel(), a shutdown leaves the provider batches running at the provider.
        After a restart the user resumes the run and collects the same batches.
        A live run has no provider batch to collect, so a shutdown stops it after the current chunk.
        """
        # Live runs (tasks without provider batches) stop after the current chunk as cancelled.
        self._cancelled.update(set(self._tasks) - set(self._batches))
        for batches in list(self._batches.values()):
            batches.stop()
        await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)
