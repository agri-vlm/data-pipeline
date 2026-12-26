"""Files and exclusive locks for one calibration run."""

from __future__ import annotations

import fcntl
import hashlib
import json
import shutil
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from src.calibration.grading_sheet import Grade, GradingItem, export_grading_sheet, load_grades
from src.calibration.report import render_report
from src.calibration.sample_division import divide_sample
from src.calibration.schema import CalibrationError, CalibrationSettings
from src.inference.cached_model import ResponseStore
from src.ingestion.curated_pair import list_pair_ids, load_pairs
from src.runs.policy import ActivePolicy, describe_rules, hash_json
from src.runs.store import RunStore
from src.translation.glossary import GlossarySettings
from src.translation.schema import TranslatedPair, TranslationSettings

if TYPE_CHECKING:
    from src.app_config import PipelineConfig


class RunDirectory:
    """Read and write calibration files under a lock for this run."""

    def __init__(
        self, root: Path, run_id: str, *, selection_id: str | None = None, pair_ids: list[str] | None = None
    ) -> None:
        self.run_id = run_id
        self.path = root / run_id
        self._root = root
        self.selection_id = selection_id
        self._pair_ids = pair_ids

    @contextmanager
    def open(self) -> Iterator[ResponseStore]:
        """Keep the run locked until the response cache closes."""
        with self.lock(), closing(ResponseStore(self.path / "responses.jsonl")) as store:
            yield store

    @contextmanager
    def lock(self) -> Iterator[None]:
        self.path.mkdir(parents=True, exist_ok=True)
        with self._lock(self.path / ".lock", "This run is busy. Try again after the step finishes."):
            yield

    def read_state(self) -> dict[str, Any] | None:
        return self._read(self.path / "state.json")

    @staticmethod
    @contextmanager
    def _lock(path: Path, busy_message: str) -> Iterator[None]:
        with path.open("a") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise CalibrationError(busy_message) from error
            yield

    def prepare_batch(self, batch: Path, glossary: GlossarySettings) -> RunStore:
        """Start a calibration batch with no saved attempts."""
        # The services skip saved rows. An old folder would hide calls and make the cost too low.
        folder = self.path / "runs" / batch
        try:
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir(parents=True)
        except OSError as error:
            raise CalibrationError(
                f"Cannot prepare an empty folder at {folder}: {error}. Check it and retry."
            ) from error
        return RunStore(folder.parent, glossary)

    def load_state(self, config: PipelineConfig) -> dict[str, Any]:
        """Resume a run with unchanged inputs or save the initial sample division."""
        settings = config.calibration
        pins = self._build_pins(config)
        state = self.read_state()
        if self.selection_id is not None:
            pins["selection"] = self.selection_id
        if state is not None:
            if state["pins"].get("selection") != self.selection_id:
                raise CalibrationError("This run uses a different sample. Reopen the run in the console.")
            changed = [name for name, digest in pins.items() if state["pins"].get(name) != digest]
            if changed:
                raise CalibrationError(f"Changed since the run started: {', '.join(changed)}. Start a new run.")
            return state

        division = divide_sample(
            self._read_groups(config.translation),
            held_out_share=settings.held_out_share,
            fold_count=settings.fold_count,
            seed=settings.seed,
            excluded_groups=self._find_opened_groups(),
        )
        state = {
            "pins": pins,
            "division": asdict(division),
            "rounds": [],
            "grid_prompts_sha256": None,
            "grid": None,
            "final": None,
        }
        self.write_state(state, settings)
        return state

    @staticmethod
    def _build_pins(config: PipelineConfig) -> dict[str, str]:
        """Hash each input except the prompts, which can change during refinement."""
        with config.translation.source.open("rb") as file:
            source_sha256 = hashlib.file_digest(file, "sha256").hexdigest()
        images_root = config.validation.images_root
        return {
            "calibration settings": hash_json(config.calibration.model_dump(mode="json")),
            "rules": hash_json(
                {
                    **describe_rules(config.translation_rules),
                    "images_root": None if images_root is None else str(images_root),
                }
            ),
            "glossary": hash_json([config.glossary.version, sorted(config.glossary.load().items())]),
            "source data": hash_json([source_sha256, config.translation.columns.model_dump(mode="json")]),
            "providers": hash_json({name: each.model_dump(mode="json") for name, each in config.providers.items()}),
        }

    def _read_groups(self, translation: TranslationSettings) -> dict[str, str]:
        pair_ids = (
            self._pair_ids if self._pair_ids is not None else list_pair_ids(translation.source, translation.columns)
        )
        return {pair.pair_id: pair.group_id for pair in load_pairs(translation.source, pair_ids, translation.columns)}

    def write_state(self, state: dict[str, Any], settings: CalibrationSettings) -> None:
        self._write(self.path / "state.json", state)
        report = render_report(self.run_id, state, settings.has_repeated_models())
        (self.path / "report.md").write_text(report, encoding="utf-8")

    def read_grades(self, name: str, pairs: Sequence[TranslatedPair], seed: int) -> dict[str, Grade] | None:
        """Create a blind grading sheet on the first call and read it on the next."""
        sheet = self.path / name
        items = [GradingItem.model_validate(pair, from_attributes=True) for pair in pairs]
        if not sheet.exists():
            export_grading_sheet(items, sheet, seed=seed)
            return None
        try:
            return load_grades(sheet, items)
        except ValueError as error:
            raise CalibrationError(str(error)) from error

    def read_locked_policy(self) -> str:
        locked = yaml.safe_load((self.path / "locked.yaml").read_text(encoding="utf-8"))
        return locked["translation"]["policy_version"]

    @classmethod
    def active_policy(cls, config: PipelineConfig, path: Path) -> ActivePolicy | None:
        """Only a successful final test can enable production with the exact file it wrote."""
        if not (config.calibration and config.translation and config.validation and config.glossary):
            return None
        if path.name != "locked.yaml" or config.calibration.has_repeated_models():
            return None
        directory = cls(config.app.data_dir / "calibration", path.resolve().parent.name)
        if path.resolve() != (directory.path / "locked.yaml").resolve():
            return None
        state = directory.read_state()
        if not state or not state["final"] or state["final"]["failures"]:
            return None
        if state["final"].get("config_sha256") != hashlib.sha256(path.read_bytes()).hexdigest():
            return None
        if config.translation.policy_version != config.validation.policy_version:
            return None
        if state["pins"]["glossary"] != hash_json([config.glossary.version, sorted(config.glossary.load().items())]):
            return None
        return ActivePolicy(config.translation.policy_version, state["pins"]["glossary"])

    def open_held_out(self, candidate_sha256: str, pair_ids: Sequence[str], translation: TranslationSettings) -> None:
        """Reserve the groups before any model call and let only the same candidate resume."""
        path = self.path / "held-out.json"
        if marker := self._read(path):
            if marker["candidate_sha256"] != candidate_sha256:
                raise CalibrationError("Held-out is already open for another candidate. Start a new run.")
            return
        groups = self._read_groups(translation)
        group_ids = {groups[pair_id] for pair_id in pair_ids}
        message = "Another run is reserving held-out groups. Run the final command again."
        with self._lock(self._root / ".held-out.lock", message):
            if self._find_opened_groups() & group_ids:
                raise CalibrationError("Another run opened some of these held-out groups. Start a new run.")
            self._write(path, {"candidate_sha256": candidate_sha256, "group_ids": sorted(group_ids)})

    def _find_opened_groups(self) -> set[str]:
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
