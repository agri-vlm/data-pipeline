"""Load and save the model choices under the data directory."""

import json
from pathlib import Path


class SettingsStore:
    """Read and write the saved choices atomically in the settings folder."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def load_choices(self) -> dict[str, str]:
        """Read the saved role to option name, or an empty dict when no save exists."""
        path = self._root / "model-choices.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def save_choices(self, choices: dict[str, str]) -> None:
        """Write the choices atomically: a temporary file, then a rename over the target."""
        self._root.mkdir(parents=True, exist_ok=True)
        path = self._root / "model-choices.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(choices, indent=2), encoding="utf-8")
        temporary.replace(path)
