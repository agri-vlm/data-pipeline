"""Translates one selected batch and saves each completed attempt."""

import asyncio
import fcntl
import hashlib
import json
from itertools import chain
from pathlib import Path
from typing import TextIO

from pydantic_ai import Agent
from pydantic_ai.models import Model

from src.ingestion.curated_pair import CuratedPair, load_pairs
from src.translation.glossary import GlossarySettings, mentions_term
from src.translation.schema import TranslatedPair, TranslationRequest, TranslationSettings, VietnamesePair


class RunConflict(Exception):
    """The request conflicts with the run's policy or saved assignments."""


class TranslationService:
    """Owns the translation model and the run artifact during a batch."""

    def __init__(self, model: Model, settings: TranslationSettings, glossary: GlossarySettings, runs: Path) -> None:
        self._settings = settings
        self._glossary = glossary
        self._runs = runs
        self._model = model
        self._agent = Agent(model, instructions=settings.prompt, output_type=VietnamesePair, retries=0)

    async def translate(self, request: TranslationRequest) -> list[TranslatedPair]:
        """Check the whole selection before inference and resume saved attempts."""
        pairs = await asyncio.to_thread(load_pairs, self._settings.source, request.pair_ids, self._settings.columns)
        glossary = self._glossary.load()
        directory = self._runs / request.run_id
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "translations.jsonl").open("a+", encoding="utf-8") as artifact:
            try:
                fcntl.flock(artifact, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RunConflict("Translation is already running for this run") from error
            saved = await asyncio.to_thread(self._read_attempts, artifact, request.run_id)
            await asyncio.to_thread(self._check_assignments, request, pairs, saved)
            self._check_policy(directory, glossary, has_translations=bool(saved))
            attempt = 2 if request.repair_feedback else 1
            results = []
            for pair in pairs:
                row = saved.get((pair.pair_id, attempt))
                if row is None:
                    previous = saved.get((pair.pair_id, 1))
                    row = await self._translate_pair(request, pair, glossary, previous)
                    artifact.write(row.model_dump_json(exclude_none=True) + "\n")
                    artifact.flush()
                results.append(row)
            return results

    @staticmethod
    def _read_attempts(artifact: TextIO, run_id: str) -> dict[tuple[str, int], TranslatedPair]:
        artifact.seek(0)
        saved = {}
        for line in artifact:
            row = TranslatedPair.model_validate_json(line)
            key = row.pair_id, row.attempt
            if row.run_id != run_id or key in saved or not line.endswith("\n"):
                raise RunConflict("Invalid translation artifact. Check the run before resuming.")
            saved[key] = row
        return saved

    def _check_policy(self, directory: Path, glossary: dict[str, str], *, has_translations: bool) -> None:
        policy = {
            **self._settings.model_dump(mode="json"),
            "model": self._model.model_name,
            "provider": self._model.system,
            "settings_sha256": hashlib.sha256(json.dumps(self._model.settings, sort_keys=True).encode()).hexdigest(),
            "glossary_version": self._glossary.version,
            "glossary_sha256": hashlib.sha256(json.dumps(sorted(glossary.items())).encode()).hexdigest(),
        }
        path = directory / "translation-policy.json"
        if not path.exists():
            if has_translations:
                raise RunConflict("Missing policy for existing translations. Start a new run.")
            path.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")
        elif json.loads(path.read_text(encoding="utf-8")) != policy:
            raise RunConflict("Translation policy changed. Start a new run.")

    @staticmethod
    def _check_assignments(
        request: TranslationRequest, pairs: list[CuratedPair], saved: dict[tuple[str, int], TranslatedPair]
    ) -> None:
        groups = {}
        images = {}
        for pair in chain(saved.values(), pairs):
            assignment = (pair.split, pair.batch_id if isinstance(pair, TranslatedPair) else request.batch_id)
            if groups.setdefault(pair.group_id, assignment) != assignment:
                raise RunConflict(f"Conflicting split or batch for group {pair.group_id}")
            if images.setdefault(pair.image_id, pair.group_id) != pair.group_id:
                raise RunConflict(f"Conflicting group for image {pair.image_id}")
        for pair in pairs:
            first = saved.get((pair.pair_id, 1))
            if first and first.model_dump(include=set(CuratedPair.model_fields)) != pair.model_dump():
                raise RunConflict(f"English input changed for {pair.pair_id}")
            if not request.repair_feedback:
                continue
            if first is None:
                raise RunConflict("Repair requires an existing translation")
            repair = saved.get((pair.pair_id, 2))
            if repair and repair.repair_feedback != request.repair_feedback:
                raise RunConflict("This pair has already been repaired")

    async def _translate_pair(
        self, request: TranslationRequest, pair: CuratedPair, glossary: dict[str, str], previous: TranslatedPair | None
    ) -> TranslatedPair:
        payload = translation_payload(pair.question_english, pair.answer_english, glossary)
        if previous:
            payload["previous_translation"] = previous.model_dump(include=set(VietnamesePair.model_fields))
            payload["repair_feedback"] = request.repair_feedback
        result = await self._agent.run(json.dumps(payload, ensure_ascii=False))
        return TranslatedPair(
            **pair.model_dump(),
            **result.output.model_dump(),
            run_id=request.run_id,
            batch_id=request.batch_id,
            attempt=2 if previous else 1,
            repair_feedback=request.repair_feedback,
        )


def translation_payload(question: str, answer: str, glossary: dict[str, str]) -> dict[str, object]:
    """Match every glossary entry independently against each source field."""
    payload: dict[str, object] = {
        "question_english": question,
        "answer_english": answer,
    }
    for field, text in (("question", question), ("answer", answer)):
        matches = {name: translation for name, translation in glossary.items() if mentions_term(text, name)}
        if matches:
            payload[f"{field}_glossary"] = matches
    return payload
