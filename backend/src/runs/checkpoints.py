"""Keep API run checkpoints separate from CLI stage artifacts."""

import fcntl
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from pydantic import TypeAdapter, ValidationError
from pydantic_ai.models.batch import Batch

from src.runs.schema import PendingBatchesSummary, RunCheckpoint, RunSummary
from src.runs.store import RunConflict, load_translations_from_directory
from src.translation.schema import TranslatedPair
from src.validation.schema import BatchGateReport, PairVerdict

logger = logging.getLogger(__name__)

_BATCH_ADAPTER = TypeAdapter(Batch)


class Checkpoints:
    def __init__(self, root: Path):
        self.root = root

    def acquire(self, run_id: str) -> TextIO:
        self.root.mkdir(parents=True, exist_ok=True)
        lock = (self.root / f"{run_id}.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            lock.close()
            raise RunConflict("Run already active") from error
        return lock

    def load(self, run_id: str) -> RunCheckpoint | None:
        try:
            content = (self.root / f"{run_id}.json").read_bytes()
        except FileNotFoundError:
            return None
        checkpoint = RunCheckpoint.model_validate_json(content)
        # Older summaries lack the source, the chunk size and the delivery.
        checkpoint.summary.dataset_id = checkpoint.dataset_id
        checkpoint.summary.processing_size = checkpoint.request.processing_size
        checkpoint.summary.delivery = checkpoint.request.delivery
        checkpoint.summary.pending_batches = self._read_pending_batches(checkpoint)
        lock = self.root / f"{run_id}.lock"
        if checkpoint.summary.started_at is None and lock.exists():
            # The first start creates the empty lock file, and nothing writes to it later.
            checkpoint.summary.started_at = datetime.fromtimestamp(lock.stat().st_mtime, UTC)
        return checkpoint

    def _read_pending_batches(self, checkpoint: RunCheckpoint) -> PendingBatchesSummary | None:
        """Summarize the saved provider batches that still wait for a result, read-only.

        Returns None for a live run, a terminal run, or when no saved batch is pending.
        The newest line of each batch ID wins, so a batch that ended or entered `canceling`
        after its creation is read with its current status, not the creation-time one.
        A corrupt line is skipped, like the batch ledger reader does.
        """
        if checkpoint.request.delivery != "batch":
            return None
        if checkpoint.summary.status != "running":
            return None
        path = self.root / checkpoint.request.mode / checkpoint.request.run_id / "provider-batches.jsonl"
        latest: dict[str, Batch] = {}
        try:
            with path.open("rb") as file:
                while line := file.readline():
                    if not line.endswith(b"\n"):
                        continue
                    try:
                        record = json.loads(line)
                        batch = _BATCH_ADAPTER.validate_python(record["batch"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    latest[batch.id] = batch
        except FileNotFoundError:
            return None
        pending = [batch for batch in latest.values() if batch.status != "ended"]
        if not pending:
            return None
        oldest = min(pending, key=lambda batch: batch.created_at)
        return PendingBatchesSummary(
            count=len(pending),
            oldest_created_at=oldest.created_at,
            phase=oldest.status,
        )

    def save(self, checkpoint: RunCheckpoint) -> None:
        """Save the checkpoint without the derived pending_batches, which load() recomputes."""
        path = self.root / f"{checkpoint.request.run_id}.json"
        temporary = path.with_suffix(".tmp")
        # pending_batches is derived from provider-batches.jsonl on load; never persist it.
        checkpoint.summary.pending_batches = None
        temporary.write_text(checkpoint.model_dump_json(), encoding="utf-8")
        temporary.replace(path)

    def get_summary(self, run_id: str) -> RunSummary | None:
        checkpoint = self.load(run_id)
        if checkpoint is None:
            return None
        if checkpoint.summary.status == "running":
            # A process can exit before it writes a terminal checkpoint.
            try:
                with self.acquire(run_id):
                    checkpoint = self.load(run_id)
                    if checkpoint.summary.status == "running":
                        checkpoint.summary.status = "failed"
                        checkpoint.summary.error = "Worker stopped before completion"
                        checkpoint.summary.pending_batches = None
            except RunConflict:
                pass
        return checkpoint.summary

    def list_runs(self) -> list[RunSummary]:
        summaries: list[RunSummary] = []
        for path in sorted(self.root.glob("*.json")):
            summary = self.get_summary(path.stem)
            if summary:
                summaries.append(summary)
        oldest = datetime.min.replace(tzinfo=UTC)
        return sorted(summaries, key=lambda summary: summary.started_at or oldest, reverse=True)

    def list_summaries_readonly(self) -> list[RunSummary]:
        """List every readable run summary, oldest first, without acquiring run locks.

        Unlike list_runs, this never rewrites a stale running status, so a discovery scan
        cannot disturb an active run. Corrupt checkpoints are skipped.
        """
        summaries: list[RunSummary] = []
        for path in sorted(self.root.glob("*.json")):
            try:
                checkpoint = self.load(path.stem)
            except (OSError, ValidationError):
                continue
            if checkpoint is not None:
                summaries.append(checkpoint.summary)
        oldest = datetime.min.replace(tzinfo=UTC)
        return sorted(summaries, key=lambda summary: summary.started_at or oldest)

    def read_policy(self, summary: RunSummary) -> dict:
        path = self.root / summary.mode / summary.run_id / "validation-policy.json"
        try:
            policy = json.loads(path.read_bytes())
        except (FileNotFoundError, ValueError) as error:
            raise RunConflict("Missing or invalid validation policy.") from error
        if not isinstance(policy, dict):
            raise RunConflict("Invalid validation policy.")
        return policy

    def read_verdicts(self, summary: RunSummary) -> Iterator[PairVerdict]:
        path = self.root / summary.mode / summary.run_id / "validations.jsonl"
        if not path.exists():
            return
        with path.open(encoding="utf-8") as rows:
            for line in rows:
                if not line.endswith("\n"):
                    break
                verdict = PairVerdict.model_validate_json(line)
                if verdict.run_id != summary.run_id or verdict.batch_id != summary.selection_id:
                    raise RunConflict("Verdict belongs to another run or batch.")
                yield verdict

    def read_pairs(self, summary: RunSummary) -> list[PairVerdict]:
        latest = {pair.pair_id: pair for pair in self.read_verdicts(summary)}
        return list(latest.values())

    def read_checkpointed_verdicts(self, summary: RunSummary) -> Iterator[PairVerdict]:
        """A failed chunk can leave complete rows beyond the last saved boundary."""
        if summary.validated == summary.total_pairs:
            yield from self.read_verdicts(summary)
            return
        checkpoint = self.load(summary.run_id)
        if not checkpoint:
            raise RunConflict("Missing checkpoint for review recovery.")
        completed = set(checkpoint.pair_ids[: summary.validated])
        for verdict in self.read_verdicts(summary):
            if verdict.pair_id in completed:
                yield verdict

    def read_verdicts_strict(self, summary: RunSummary) -> list[PairVerdict]:
        """Read every verdict row, rejecting a truncated, foreign or duplicate artifact.

        A missing file returns no verdicts, so the completeness check can name every missing pair.
        """
        path = self.root / summary.mode / summary.run_id / "validations.jsonl"
        verdicts = []
        seen = set()
        try:
            with path.open(encoding="utf-8") as rows:
                for line in rows:
                    if not line.endswith("\n"):
                        raise RunConflict("Truncated validation artifact. Check the run before gating.")
                    try:
                        verdict = PairVerdict.model_validate_json(line)
                    except ValidationError as error:
                        raise RunConflict("Invalid validation artifact line.") from error
                    if verdict.run_id != summary.run_id:
                        raise RunConflict(f"Verdict for pair {verdict.pair_id} belongs to another run.")
                    if verdict.batch_id != summary.selection_id:
                        raise RunConflict(f"Verdict for pair {verdict.pair_id} belongs to another batch.")
                    key = (verdict.pair_id, verdict.attempt)
                    if key in seen:
                        raise RunConflict(f"Duplicate verdict for pair {verdict.pair_id} attempt {verdict.attempt}.")
                    seen.add(key)
                    verdicts.append(verdict)
        except FileNotFoundError:
            return []
        return verdicts

    def read_translations_strict(self, summary: RunSummary) -> tuple[dict[tuple[str, int], TranslatedPair], str]:
        """Read the translations and the SHA-256 of their policy, rejecting a corrupt artifact."""
        return load_translations_from_directory(self.root / summary.mode / summary.run_id, summary.run_id)

    def save_gate_report(self, summary: RunSummary, report: BatchGateReport) -> None:
        """Write one gate report atomically under the run folder, never in the api-runs root."""
        directory = self.root / summary.mode / summary.run_id / "gate-reports"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{report.gate_run_id}.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(report.model_dump_json(), encoding="utf-8")
        temporary.replace(path)

    def read_gate_reports(self, summary: RunSummary) -> list[BatchGateReport]:
        """Read every valid saved gate report of a run, newest first."""
        directory = self.root / summary.mode / summary.run_id / "gate-reports"
        if not directory.is_dir():
            return []
        reports = []
        for path in directory.glob("*.json"):
            try:
                reports.append(BatchGateReport.model_validate_json(path.read_bytes()))
            except (OSError, ValidationError) as error:
                logger.warning("Skipping corrupt gate report %s: %s", path.name, error)
        return sorted(reports, key=lambda report: report.created_at, reverse=True)

    def find_referencing_runs(self, dataset_id: str, selection_ids: set[str]) -> list[tuple[str, bool]]:
        """Read checkpoints without locks and return runs that reference the dataset or its selections.

        Each result is `(run_id, has_gate_reports)`. This never calls `get_summary`,
        which can acquire run locks and rewrite a stale running status.
        """
        referencing = []
        for path in sorted(self.root.glob("*.json")):
            try:
                checkpoint = self.load(path.stem)
            except (OSError, ValidationError) as error:
                raise ValueError(f"The run checkpoint {path.name} is not readable. Repair it first.") from error
            if checkpoint is None:
                continue
            if (
                checkpoint.dataset_id == dataset_id
                or checkpoint.request.selection_id in selection_ids
                or checkpoint.summary.selection_id in selection_ids
            ):
                has_gate_reports = bool(self.read_gate_reports(checkpoint.summary))
                referencing.append((checkpoint.request.run_id, has_gate_reports))
        return referencing
