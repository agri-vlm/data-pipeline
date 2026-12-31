"""Load and save the model settings file under the data directory."""

import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from src.inference.metered_model import ModelPrice


class SavedProvider(BaseModel):
    """The saved base URL of one provider."""

    model_config = ConfigDict(extra="forbid")

    base_url: str | None = None


class SavedRole(BaseModel):
    """The saved model and thinking of one role."""

    model_config = ConfigDict(extra="forbid")

    model: str | None = None
    thinking: str | None = None


class SavedModels(BaseModel):
    """The content of models.json."""

    model_config = ConfigDict(extra="forbid")

    providers: dict[str, SavedProvider]
    roles: dict[str, SavedRole]
    prices: dict[str, ModelPrice]
    yaml_sha256: str


class SettingsStore:
    """Read and write models.json atomically in the settings folder."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def load_models(self) -> SavedModels | None:
        """Read the saved settings, or None when no save exists."""
        path = self._root / "models.json"
        if not path.exists():
            return None
        return SavedModels.model_validate_json(path.read_text(encoding="utf-8"))

    def save_models(self, saved: SavedModels) -> None:
        """Write a mode 0600 temporary file, then rename it over models.json."""
        self._root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self._root, 0o700)
        temporary = self._root / "models.json.tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(saved.model_dump_json(indent=2))
        temporary.replace(self._root / "models.json")
