"""Load and save the settings files under the data directory."""

import json
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, SecretStr
from pydantic_ai.settings import ThinkingLevel

from src.inference.metered_model import ModelPrice


class SavedProvider(BaseModel):
    """The saved base URL of one provider."""

    model_config = ConfigDict(extra="forbid")

    base_url: str | None = None


class SavedRole(BaseModel):
    """The saved model and thinking of one role."""

    model_config = ConfigDict(extra="forbid")

    model: str | None = None
    thinking: ThinkingLevel | None = None


class SavedModels(BaseModel):
    """The content of models.json."""

    model_config = ConfigDict(extra="forbid")

    providers: dict[str, SavedProvider]
    roles: dict[str, SavedRole]
    prices: dict[str, ModelPrice]
    yaml_sha256: str


class SavedApiKey(BaseModel):
    """The saved key of one provider and the base URL it was entered for."""

    model_config = ConfigDict(extra="forbid")

    key: SecretStr
    base_url: str | None = None


class SavedApiKeys(BaseModel):
    """The content of api-keys.json."""

    # A broken file stops the startup, and the error text must not repeat a key.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    providers: dict[str, SavedApiKey]


class SettingsStore:
    """Read and write the settings files atomically in the settings folder."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def load_models(self) -> SavedModels | None:
        """Read the saved models, or None when no save exists."""
        path = self._root / "models.json"
        if not path.exists():
            return None
        return SavedModels.model_validate_json(path.read_text(encoding="utf-8"))

    def load_api_keys(self) -> SavedApiKeys:
        """Read the saved keys."""
        path = self._root / "api-keys.json"
        if not path.exists():
            return SavedApiKeys(providers={})
        return SavedApiKeys.model_validate_json(path.read_text(encoding="utf-8"))

    def save_models(self, saved: SavedModels) -> None:
        """Write models.json."""
        self._write(self._root / "models.json", saved.model_dump_json(indent=2))

    def save_api_keys(self, saved: SavedApiKeys) -> None:
        """Write api-keys.json. This is the only place that unpacks a secret."""
        content = json.dumps(
            {
                "providers": {
                    name: {"key": entry.key.get_secret_value(), "base_url": entry.base_url}
                    for name, entry in saved.providers.items()
                }
            },
            indent=2,
        )
        self._write(self._root / "api-keys.json", content)

    def _write(self, path: Path, content: str) -> None:
        """Write a mode 0600 temporary file, then rename it over the target."""
        self._root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self._root, 0o700)
        temporary = path.parent / (path.name + ".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(content)
        temporary.replace(path)
