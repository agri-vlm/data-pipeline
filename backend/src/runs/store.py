"""Persist translation attempts and verdicts under one policy per stage and run."""

import fcntl
import hashlib
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, TextIO

from pydantic import ValidationError

from src.runs.policy import ActivePolicy, hash_json
from src.translation.glossary import GlossarySettings
from src.translation.schema import TranslatedPair
from src.validation.schema import PairVerdict

Stage = Literal["translation", "validation"]


class RunConflict(Exception):
    """The request conflicts with the run's policy, lock or saved data."""


def load_translations_from_directory(directory: Path, run_id: str) -> tuple[dict[tuple[str, int], TranslatedPair], str]:
    """Read translations and policy SHA-256 strictly, iterating lines directly so Unicode separators stay intact."""
    policy_path = directory / "translation-policy.json"
    artifact_path = directory / "translations.jsonl"
    if not policy_path.is_file() or not artifact_path.is_file():
        raise RunConflict("Missing translation artifact or policy for this run")
    policy_bytes = policy_path.read_bytes()
    try:
        json.loads(policy_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RunConflict("Invalid translation policy artifact") from error
    policy_sha256 = hashlib.sha256(policy_bytes).hexdigest()

    translations: dict[tuple[str, int], TranslatedPair] = {}
    try:
        with artifact_path.open(encoding="utf-8") as rows:
            for line in rows:
                if not line.endswith("\n"):
                    raise RunConflict("Invalid translation artifact. Check the run before validating.")
                try:
                    pair = TranslatedPair.model_validate_json(line)
                except ValidationError as error:
                    raise RunConflict("Invalid translation artifact line") from error
                key = (pair.pair_id, pair.attempt)
                if pair.run_id != run_id or key in translations:
                    raise RunConflict("Invalid or duplicate translation entry in artifact")
                translations[key] = pair
    except UnicodeDecodeError as error:
        raise RunConflict("Invalid translation artifact encoding") from error
    return translations, policy_sha256


class RunStore:
    """Manage the files that translation and validation share."""

    def __init__(self, root: Path, glossary: GlossarySettings, policy: ActivePolicy | None = None) -> None:
        self._root = root
        self.glossary = glossary
        self._policy = policy

    @contextmanager
    def open_artifact(self, run_id: str, stage: Stage) -> Iterator[TextIO]:
        """Hold the stage lock until the batch finishes or fails."""
        directory = self._root / run_id
        if stage == "translation":
            directory.mkdir(parents=True, exist_ok=True)
        elif not directory.is_dir():
            raise RunConflict("Missing translation artifact or policy for this run")
        with (directory / f"{stage}s.jsonl").open("a+", encoding="utf-8") as artifact:
            try:
                fcntl.flock(artifact, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RunConflict(f"{stage.title()} is already running for this run") from error
            artifact.seek(0)
            yield artifact

    def pin_policy(
        self, run_id: str, stage: Stage, policy: dict[str, object], glossary: Mapping[str, str], *, has_rows: bool
    ) -> None:
        """Write the policy once and reject changes before appending any rows."""
        if self._policy and self._policy.glossary_sha256 != hash_json(
            [self.glossary.version, sorted(glossary.items())]
        ):
            raise RunConflict("The glossary changed after calibration. Restore the verified glossary.")
        policy = {
            **policy,
            "glossary_version": self.glossary.version,
            "glossary_sha256": hash_json(sorted(glossary.items())),
        }
        path = self._root / run_id / f"{stage}-policy.json"
        if not path.exists():
            if has_rows:
                rows = "translations" if stage == "translation" else "verdicts"
                raise RunConflict(f"Missing policy for existing {rows}. Start a new run.")
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(path)
            return
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            if stage == "translation":
                raise
            raise RunConflict("Invalid validation policy artifact") from error
        if existing != policy:
            raise RunConflict(f"{stage.title()} policy changed. Start a new run.")

    @staticmethod
    def append(artifact: TextIO, row: TranslatedPair) -> None:
        """Flush each completed attempt so a retry can resume from it."""
        artifact.write(row.model_dump_json(exclude_none=True) + "\n")
        artifact.flush()

    @staticmethod
    def read_attempts(artifact: TextIO, run_id: str) -> dict[tuple[str, int], TranslatedPair]:
        saved = {}
        for line in artifact:
            row = TranslatedPair.model_validate_json(line)
            key = row.pair_id, row.attempt
            if row.run_id != run_id or key in saved or not line.endswith("\n"):
                raise RunConflict("Invalid translation artifact. Check the run before resuming.")
            saved[key] = row
        return saved

    def load_translations(self, run_id: str) -> tuple[dict[tuple[str, int], TranslatedPair], str]:
        """Read the translations under a shared lock that refuses a running translation."""
        directory = self._root / run_id
        try:
            artifact = (directory / "translations.jsonl").open(encoding="utf-8")
        except FileNotFoundError as error:
            raise RunConflict("Missing translation artifact or policy for this run") from error
        with artifact:
            # Translation takes this lock before it writes the policy, so a held lock means a running translation.
            try:
                fcntl.flock(artifact, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RunConflict("Translation is already running for this run") from error
            return load_translations_from_directory(directory, run_id)

    @staticmethod
    def read_verdicts(
        artifact: TextIO,
        run_id: str,
        translations: Mapping[tuple[str, int], TranslatedPair],
    ) -> dict[tuple[str, int], PairVerdict]:
        saved: dict[tuple[str, int], PairVerdict] = {}
        translation_fields = set(TranslatedPair.model_fields)
        for line in artifact:
            if not line.endswith("\n"):
                raise RunConflict("Invalid validation artifact. Check the run before resuming.")
            try:
                verdict = PairVerdict.model_validate_json(line)
            except ValidationError as error:
                raise RunConflict("Invalid validation artifact line") from error
            key = (verdict.pair_id, verdict.attempt)
            if verdict.run_id != run_id or key in saved:
                raise RunConflict("Invalid validation artifact. Check the run before resuming.")
            current_pair = translations.get(key)
            if current_pair is not None and verdict.model_dump(include=translation_fields) != current_pair.model_dump():
                raise RunConflict(f"Translation changed for saved verdict {verdict.pair_id} attempt {verdict.attempt}")
            saved[key] = verdict
        return saved
