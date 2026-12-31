"""Run translation and validation in resumable chunks."""

import asyncio
from collections import Counter
from datetime import UTC, datetime
from typing import TextIO

from pydantic_ai.exceptions import ModelQuotaExceededError
from pydantic_ai.models import Model

from src.app_config import PipelineConfig
from src.datasets.service import DatasetService
from src.datasets.store import DatasetConflict
from src.inference.metered_model import MeteredModel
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
            checkpoint.summary.status = "running"
            checkpoint.summary.error = None
            # Keep the checkpoint's automated counts independent of human decisions.
            response = checkpoint.summary.model_copy(deep=True)
            if self._reviews and response.counts_by_status.get("pending"):
                await asyncio.to_thread(self._reviews.apply_counts, [response])
            # The dataset lock can wait for a delete, so it must not block the event loop.
            await asyncio.to_thread(self._save_with_selection, checkpoint)
            self._tasks[run_id] = asyncio.create_task(self._execute(checkpoint, lock))
            return response
        except BaseException:
            lock.close()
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

    async def _execute(self, checkpoint: RunCheckpoint, lock: TextIO) -> None:
        summary = checkpoint.summary
        with lock:
            try:
                await self._process(checkpoint)
            except Exception as error:
                summary.status = "failed"
                if isinstance(error, ModelQuotaExceededError):
                    summary.error = "The provider account has no credit, or it reached a spend limit."
                else:
                    summary.error = str(error) if isinstance(error, RunConflict) else type(error).__name__
            finally:
                self._tasks.pop(summary.run_id)
                self._cancelled.discard(summary.run_id)
                self._checkpoints.save(checkpoint)

    async def _process(self, checkpoint: RunCheckpoint) -> None:
        config = self._config
        request = checkpoint.request
        summary = checkpoint.summary
        if not (config.translation and config.validation and config.translation_rules and config.glossary):
            raise RunConflict("Missing pipeline settings")
        if "translation" not in self._models:
            raise RunConflict("Missing translation model")
        models = self._meter_models(summary)
        runs = RunStore(self._checkpoints.root / request.mode, config.glossary, self._policy)
        settings = config.translation.model_copy(update={"source": checkpoint.source})
        translation = TranslationService(Translator(models["translation"], settings), runs)
        validation = ValidationService.build(config.validation, config.translation_rules, models, runs, translation)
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

    def _meter_models(self, summary: RunSummary) -> dict[str, Model]:
        if summary.usage is None:
            # The first part of this run has no token counts, so a total would be wrong.
            return self._models
        prices = self._config.effective_prices
        names = {role: config.model for role, config in self._config.models.items()}
        return {
            role: MeteredModel(model, summary.usage, prices.get(names.get(role)))
            for role, model in self._models.items()
        }

    async def cancel(self, run_id: str) -> RunSummary:
        task = self._tasks.get(run_id)
        if task:
            self._cancelled.add(run_id)
            await asyncio.shield(task)
        summary = self._checkpoints.get_summary(run_id)
        if summary is None:
            raise KeyError(run_id)
        if summary.status == "running":
            raise RunConflict("Run belongs to another worker")
        if self._reviews and summary.counts_by_status.get("pending"):
            await asyncio.to_thread(self._reviews.apply_counts, [summary])
        return summary

    async def close(self) -> None:
        self._cancelled.update(self._tasks)
        await asyncio.gather(*self._tasks.values())
