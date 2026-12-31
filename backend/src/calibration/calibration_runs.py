"""Find saved calibration runs across the calibration folder."""

import json
from pathlib import Path

import yaml


class CalibrationRuns:
    """Look up every saved calibration run. `RunDirectory` owns the files of one run."""

    def __init__(self, root: Path) -> None:
        self._root = root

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
