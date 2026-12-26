"""The folder of one calibration run: its lock, its state and its held-out marker."""

import fcntl
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class RunBusy(Exception):
    """Another process works in this calibration run."""


class RunDirectory:
    """Reads and writes the files of one run, under the folder that holds all runs."""

    def __init__(self, root: Path, run_id: str) -> None:
        self.path = root / run_id
        self._root = root

    @contextmanager
    def lock(self) -> Iterator[None]:
        self.path.mkdir(parents=True, exist_ok=True)
        with self._lock(self.path / ".lock", f"Another process works in {self.path}"):
            yield

    @staticmethod
    @contextmanager
    def _lock(path: Path, busy_message: str) -> Iterator[None]:
        with path.open("a") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RunBusy(busy_message) from error
            yield

    def read_state(self) -> dict[str, Any] | None:
        return self._read(self.path / "state.json")

    def write_state(self, state: dict[str, Any]) -> None:
        self._write(self.path / "state.json", state)

    def read_marker(self) -> dict[str, Any] | None:
        return self._read(self.path / "held-out.json")

    def claim_held_out(self, candidate_sha256: str, group_ids: set[str]) -> bool:
        """Reserve the groups before any other run can check the same markers."""
        message = "Another run is reserving held-out groups. Run the final command again."
        with self._lock(self._root / ".held-out.lock", message):
            if self.find_opened_groups() & group_ids:
                return False
            marker = {"candidate_sha256": candidate_sha256, "group_ids": sorted(group_ids)}
            self._write(self.path / "held-out.json", marker)
            return True

    def find_opened_groups(self) -> set[str]:
        """The held-out leaf groups that any other run has opened."""
        return {
            group_id
            for path in self._root.glob("*/held-out.json")
            if path.parent != self.path
            for group_id in self._read(path)["group_ids"]
        }

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    @staticmethod
    def _write(path: Path, content: dict[str, Any]) -> None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
