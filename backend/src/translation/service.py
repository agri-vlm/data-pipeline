"""Translate a selected batch and resume saved attempts."""

import asyncio
from itertools import chain

from src.ingestion.curated_pair import CuratedPair, load_pairs
from src.runs.store import RunConflict, RunStore
from src.translation.schema import TranslatedPair, TranslationRequest
from src.translation.translator import Translator


class TranslationService:
    """Check assignments and policy before sending any pair to the translator."""

    def __init__(self, translator: Translator, runs: RunStore) -> None:
        self._translator = translator
        self._runs = runs

    async def translate(self, request: TranslationRequest) -> list[TranslatedPair]:
        """Translate missing attempts and return the requested pairs in order."""
        settings = self._translator.settings
        pairs = await asyncio.to_thread(load_pairs, settings.source, request.pair_ids, settings.columns)
        glossary = self._runs.glossary.load()
        with self._runs.open_artifact(request.run_id, "translation") as artifact:
            saved = await asyncio.to_thread(self._runs.read_attempts, artifact, request.run_id)
            await asyncio.to_thread(self._check_assignments, request, pairs, saved)
            self._runs.pin_policy(
                request.run_id, "translation", self._translator.policy, glossary, has_rows=bool(saved)
            )
            results = []
            for pair in pairs:
                first = saved.get((pair.pair_id, 1))
                row = saved.get((pair.pair_id, 2)) if request.repair_feedback else first
                if row is None:
                    row = await self._translator.translate(request, pair, glossary, first)
                    self._runs.append(artifact, row)
                results.append(row)
            return results

    @staticmethod
    def _check_assignments(
        request: TranslationRequest, pairs: list[CuratedPair], saved: dict[tuple[str, int], TranslatedPair]
    ) -> None:
        groups = {}
        images = {}
        existing = ((pair, pair.batch_id) for pair in saved.values())
        selected = ((pair, request.batch_id) for pair in pairs)
        for pair, batch_id in chain(existing, selected):
            assignment = (pair.split, batch_id)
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
