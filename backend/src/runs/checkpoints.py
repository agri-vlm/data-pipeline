"""Keep API run checkpoints separate from CLI stage artifacts."""

import fcntl
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from src.runs.schema import RunCheckpoint, RunSummary
from src.runs.store import RunConflict
from src.validation.schema import PairVerdict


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
        # Older summaries lack the source and the chunk size.
        checkpoint.summary.dataset_id = checkpoint.dataset_id
        checkpoint.summary.processing_size = checkpoint.request.processing_size
        lock = self.root / f"{run_id}.lock"
        if checkpoint.summary.started_at is None and lock.exists():
            # The first start creates the empty lock file, and nothing writes to it later.
            checkpoint.summary.started_at = datetime.fromtimestamp(lock.stat().st_mtime, UTC)
        return checkpoint

    def save(self, checkpoint: RunCheckpoint) -> None:
        path = self.root / f"{checkpoint.request.run_id}.json"
        temporary = path.with_suffix(".tmp")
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

    def read_pairs(self, summary: RunSummary) -> list[PairVerdict]:
        path = self.root / summary.mode / summary.run_id / "validations.jsonl"
        if not path.exists():
            return []
        latest = {}
        with path.open(encoding="utf-8") as rows:
            for line in rows:
                if not line.endswith("\n"):
                    break
                verdict = PairVerdict.model_validate_json(line)
                latest[verdict.pair_id] = verdict
        return list(latest.values())
