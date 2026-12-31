"""The prompt registry and the active prompt state under the data directory."""

import hashlib
import logging
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from src.prompts.schema import PromptKind, PromptOrigin

logger = logging.getLogger(__name__)


def hash_prompt(content: str) -> str:
    """The registry identity of a prompt: the SHA-256 of its stripped content."""
    return hashlib.sha256(content.strip().encode("utf-8")).hexdigest()


class SavedPromptVersion(BaseModel):
    """One immutable prompt version in registry.json."""

    model_config = ConfigDict(extra="forbid")

    version: int
    sha256: str
    content: str
    note: str | None = None
    origins: list[PromptOrigin] = Field(default_factory=list)


class PromptRegistry(BaseModel):
    """The content of registry.json: both families, versions in creation order."""

    model_config = ConfigDict(extra="forbid")

    translation: list[SavedPromptVersion] = Field(default_factory=list)
    validation: list[SavedPromptVersion] = Field(default_factory=list)

    def versions(self, kind: PromptKind) -> list[SavedPromptVersion]:
        return self.translation if kind == "translation" else self.validation

    def find(self, kind: PromptKind, sha256: str) -> SavedPromptVersion | None:
        return next((version for version in self.versions(kind) if version.sha256 == sha256), None)

    def find_version(self, kind: PromptKind, number: int) -> SavedPromptVersion | None:
        return next((version for version in self.versions(kind) if version.version == number), None)

    def register(
        self, kind: PromptKind, content: str, origin: PromptOrigin, note: str | None = None
    ) -> tuple[SavedPromptVersion, bool]:
        """Add a prompt when new, or record a new origin. Returns the version and whether anything changed."""
        sha256 = hash_prompt(content)
        existing = self.find(kind, sha256)
        if existing is not None:
            if origin in existing.origins:
                return existing, False
            existing.origins.append(origin)
            return existing, True
        version = SavedPromptVersion(
            version=len(self.versions(kind)) + 1,
            sha256=sha256,
            content=content.strip(),
            note=note,
            origins=[origin],
        )
        self.versions(kind).append(version)
        return version, True


class SavedPromptState(BaseModel):
    """The content of active.json: the activated prompts and the console production run."""

    model_config = ConfigDict(extra="forbid")

    translation_sha256: str | None = None
    validation_sha256: str | None = None
    active_locked_run_id: str | None = None


class PromptStore:
    """Read and write the prompt files atomically under one process-wide lock."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._lock = threading.RLock()

    @contextmanager
    def lock(self) -> Iterator[None]:
        with self._lock:
            yield

    def load_registry(self) -> PromptRegistry:
        """Read registry.json, or quarantine a corrupt file and return an empty registry."""
        path = self._root / "registry.json"
        if not path.exists():
            return PromptRegistry()
        raw = path.read_text(encoding="utf-8")
        try:
            return PromptRegistry.model_validate_json(raw)
        except ValueError as error:
            self._quarantine(path, error)
            return PromptRegistry()

    def save_registry(self, registry: PromptRegistry) -> None:
        self._write(self._root / "registry.json", registry.model_dump_json(indent=2))

    def load_active(self) -> SavedPromptState:
        """Read active.json, or quarantine a corrupt file and return an empty state."""
        path = self._root / "active.json"
        if not path.exists():
            return SavedPromptState()
        raw = path.read_text(encoding="utf-8")
        try:
            return SavedPromptState.model_validate_json(raw)
        except ValueError as error:
            self._quarantine(path, error)
            return SavedPromptState()

    def save_active(self, state: SavedPromptState) -> None:
        self._write(self._root / "active.json", state.model_dump_json(indent=2))

    @staticmethod
    def _quarantine(path: Path, error: ValueError) -> None:
        """Move a corrupt prompt file aside before recovery so user prompts are not overwritten."""
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        backup = path.with_name(f"{path.name}.corrupt-{stamp}")
        try:
            os.replace(path, backup)
            logger.warning("Moved corrupt prompt file %s to %s: %s", path, backup, error)
        except OSError as move_error:
            logger.warning("Could not move corrupt prompt file %s aside: %s (%s)", path, move_error, error)

    def _write(self, path: Path, content: str) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        temporary = path.parent / (path.name + ".tmp")
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
