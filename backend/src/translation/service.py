"""Translate a selected batch and resume saved attempts."""

import asyncio
from typing import TextIO

from src.inference.wave import run_wave
from src.ingestion.curated_pair import CuratedPair, load_pairs
from src.runs.store import RunConflict, RunStore
from src.translation.schema import TranslatedPair, TranslationRequest
from src.translation.translator import Translator


class TranslationService:
    """Check assignments and policy before sending any pair to the translator."""

    def __init__(self, translator: Translator, runs: RunStore, *, together: bool = False) -> None:
        self._translator = translator
        self._runs = runs
        self._together = together

    async def translate(self, request: TranslationRequest) -> list[TranslatedPair]:
        """Translate missing attempts and return the requested pairs in order."""
        return await self._translate_requests([request])

    async def repair(self, requests: list[TranslationRequest]) -> list[TranslatedPair]:
        """Repair one pair per request in one wave, under one lock of the artifact."""
        return await self._translate_requests(requests)

    async def _translate_requests(self, requests: list[TranslationRequest]) -> list[TranslatedPair]:
        """Check and translate the missing rows of the requests in one wave, under one lock of the artifact."""
        settings = self._translator.settings
        pair_ids = [pair_id for request in requests for pair_id in request.pair_ids]
        pairs = await asyncio.to_thread(load_pairs, settings.source, pair_ids, settings.columns)
        by_id = {pair.pair_id: pair for pair in pairs}
        glossary = self._runs.glossary.load()
        run_id = requests[0].run_id
        with self._runs.open_artifact(run_id, "translation") as artifact:
            saved = await asyncio.to_thread(self._runs.read_attempts, artifact, run_id)
            groups, images = await asyncio.to_thread(self._saved_assignments, saved)
            items = []
            for request in requests:
                selected = [by_id[pair_id] for pair_id in request.pair_ids]
                await asyncio.to_thread(self._check_assignments, request, selected, saved, groups, images)
                items.extend((request, pair) for pair in selected)
            self._runs.pin_policy(run_id, "translation", self._translator.policy, glossary, has_rows=bool(saved))
            return await self._translate_wave(artifact, items, saved, glossary)

    async def _translate_wave(
        self,
        artifact: TextIO,
        items: list[tuple[TranslationRequest, CuratedPair]],
        saved: dict[tuple[str, int], TranslatedPair],
        glossary: dict[str, str],
    ) -> list[TranslatedPair]:
        """Translate the missing rows of the items in one wave and append each row when it is ready."""

        async def translate_one(request: TranslationRequest, pair: CuratedPair) -> TranslatedPair:
            first = saved.get((pair.pair_id, 1))
            row = saved.get((pair.pair_id, 2)) if request.repair_feedback else first
            if row is None:
                row = await self._translator.translate(request, pair, glossary, first)
                self._runs.append(artifact, row)
            return row

        return await run_wave([translate_one(request, pair) for request, pair in items], together=self._together)

    @staticmethod
    def _saved_assignments(
        saved: dict[tuple[str, int], TranslatedPair],
    ) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
        """Scan the saved rows once per wave: the split and batch of each group, and the group of each image."""
        groups: dict[str, tuple[str, str]] = {}
        images: dict[str, str] = {}
        for pair in saved.values():
            assignment = (pair.split, pair.batch_id)
            if groups.setdefault(pair.group_id, assignment) != assignment:
                raise RunConflict(f"Conflicting split or batch for group {pair.group_id}")
            if images.setdefault(pair.image_id, pair.group_id) != pair.group_id:
                raise RunConflict(f"Conflicting group for image {pair.image_id}")
        return groups, images

    @staticmethod
    def _check_assignments(
        request: TranslationRequest,
        pairs: list[CuratedPair],
        saved: dict[tuple[str, int], TranslatedPair],
        groups: dict[str, tuple[str, str]],
        images: dict[str, str],
    ) -> None:
        """Check one request's pairs against the saved assignments and against each other."""
        seen_groups: dict[str, tuple[str, str]] = {}
        seen_images: dict[str, str] = {}
        for pair in pairs:
            assignment = (pair.split, request.batch_id)
            known = groups.get(pair.group_id)
            if known is None:
                known = seen_groups.setdefault(pair.group_id, assignment)
            if known != assignment:
                raise RunConflict(f"Conflicting split or batch for group {pair.group_id}")
            known_image = images.get(pair.image_id)
            if known_image is None:
                known_image = seen_images.setdefault(pair.image_id, pair.group_id)
            if known_image != pair.group_id:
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
