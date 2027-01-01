"""Find and read saved calibration runs across the calibration folder."""

import json
from pathlib import Path
from typing import Any

import yaml


class CalibrationRuns:
    """Look up every saved calibration run without a lock. `RunDirectory` writes the files of one run."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def list_run_dirs(self) -> list[Path]:
        """Return every run directory, sorted. A missing root gives an empty list."""
        if not self._root.is_dir():
            return []
        return sorted(path for path in self._root.glob("*/") if path.is_dir())

    def read_state(self, run_dir: Path) -> dict[str, Any] | None:
        """Read state.json of one run. Return None when it is missing, unreadable or not an object."""
        try:
            state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return state if isinstance(state, dict) else None

    def read_locked_policy_version(self, run_dir: Path) -> str | None:
        """Read the policy version of locked.yaml. Return None when it is missing or unreadable."""
        try:
            locked = yaml.safe_load((run_dir / "locked.yaml").read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError):
            return None
        translation = locked.get("translation") if isinstance(locked, dict) else None
        return translation.get("policy_version") if isinstance(translation, dict) else None

    def find_referencing_runs(self, selection_ids: set[str], dataset_path: Path) -> list[str]:
        """Return the run IDs that pin a selection or lock the dataset file as their source."""
        referencing = set()
        for state_path in self._root.glob("*/state.json"):
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise ValueError(f"The calibration run {state_path.parent.name} is not readable.") from error
            if state and state.get("pins", {}).get("selection") in selection_ids:
                referencing.add(state_path.parent.name)
        resolved_dataset = dataset_path.resolve()
        for locked_path in self._root.glob("*/locked.yaml"):
            try:
                locked = yaml.safe_load(locked_path.read_text(encoding="utf-8"))
                source = locked["translation"]["source"]
            except (OSError, yaml.YAMLError, UnicodeDecodeError, KeyError, TypeError) as error:
                raise ValueError(f"The locked policy of {locked_path.parent.name} is not readable.") from error
            if (locked_path.parent / source).resolve() == resolved_dataset:
                referencing.add(locked_path.parent.name)
        return sorted(referencing)
