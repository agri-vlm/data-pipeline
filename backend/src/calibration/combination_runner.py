"""Runs one combination on given pairs through the unchanged translation and validation services."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic_ai.models import Model

from src.calibration.run_directory import RunDirectory
from src.calibration.schema import JUDGE_ROLES, CandidateModel, Combination
from src.inference.cached_model import CachedModel, ResponseStore
from src.translation.schema import TranslatedPair, TranslationRequest
from src.translation.service import TranslationService
from src.translation.translator import Translator
from src.validation.judges import JudgePanel
from src.validation.rules import check_pair
from src.validation.schema import JudgeVote, PairVerdict, ValidationRequest
from src.validation.service import ValidationService

if TYPE_CHECKING:
    from src.app_config import PipelineConfig

_BATCH_ID = "calibration"


class ProviderFailure(Exception):
    """A provider call failed, so the results would not show what the models do."""


@dataclass(frozen=True)
class Judge:
    """One judge seat. Equal judges have different labels, so that each one votes on its own."""

    role: str
    label: str
    replicate: str
    candidate: CandidateModel


@dataclass(frozen=True)
class CombinationRun:
    """The verdicts of one combination on some pairs, with the cost and latency of every call."""

    attempts: dict[str, list[PairVerdict]]
    cost: float
    latency_seconds: float


class CombinationRunner:
    """Owns the shared response store and builds the cached models of each run."""

    def __init__(
        self, config: PipelineConfig, models: Mapping[str, Model], directory: RunDirectory, store: ResponseStore
    ) -> None:
        self._config = config
        self._models = models
        self._directory = directory
        self._store = store
        self._judge_ranks = config.calibration.rank_judges()

    def seat_judges(self, judges: Sequence[CandidateModel]) -> list[Judge]:
        """Give each judge a role and a replicate that no other judge of the combination has."""
        seats: list[Judge] = []
        for role, candidate in zip(JUDGE_ROLES, judges, strict=True):
            earlier = sum(seat.candidate.name == candidate.name for seat in seats)
            label = f"{candidate.name}#{earlier + 1}" if earlier else candidate.name
            # Keep the first vote of a model shared across combinations.
            rank = self._judge_ranks[candidate.name]
            replicate = str(earlier + 1) if earlier else ""
            if rank:
                replicate = f"{rank}.{earlier + 1}"
            seats.append(Judge(role, label, replicate, candidate))
        return seats

    async def run(
        self, combination: Combination, min_pass_votes: int, pair_ids: Sequence[str], batch: Path
    ) -> CombinationRun:
        """Translate, validate and repair the pairs in an empty folder."""
        translator = self._cache(combination.translator)
        seats = self.seat_judges(combination.judges)
        judge_models = {seat.role: self._cache(seat.candidate, seat.replicate) for seat in seats}
        runs = self._directory.prepare_batch(batch, self._config.glossary)
        service = TranslationService(Translator(translator, self._config.translation), runs)
        settings = combination.build_validation_settings(self._config.validation, min_pass_votes)
        validation = ValidationService.build(
            settings,
            self._config.translation_rules,
            {"translation": translator, **judge_models},
            runs,
            service,
        )
        request = TranslationRequest(run_id=batch.name, batch_id=_BATCH_ID, pair_ids=list(pair_ids))
        await service.translate(request)
        summary = await validation.validate(ValidationRequest(run_id=batch.name, batch_id=_BATCH_ID))
        attempts: dict[str, list[PairVerdict]] = {}
        for verdict in summary.verdicts:
            self._check_votes(verdict.judge_votes)
            attempts.setdefault(verdict.pair_id, []).append(verdict)
        cached = [(combination.translator, translator)]
        cached += [(seat.candidate, judge_models[seat.role]) for seat in seats]
        cost = sum(
            call.input_tokens * candidate.input_price + call.output_tokens * candidate.output_price
            for candidate, model in cached
            for call in model.calls
        )
        latency = sum(call.latency_seconds for _, model in cached for call in model.calls)
        return CombinationRun(attempts, cost / 1_000_000, latency)

    async def translate(self, translator: CandidateModel, pair_ids: Sequence[str], batch: Path) -> list[TranslatedPair]:
        """Translate the pairs once in an empty folder, without validation."""
        model = self._cache(translator)
        runs = self._directory.prepare_batch(batch, self._config.glossary)
        service = TranslationService(Translator(model, self._config.translation), runs)
        request = TranslationRequest(run_id=batch.name, batch_id=_BATCH_ID, pair_ids=list(pair_ids))
        return await service.translate(request)

    async def vote(self, seats: Sequence[Judge], pairs: Sequence[TranslatedPair]) -> list[list[JudgeVote]]:
        """Collect the votes of the judges on each pair, with the warnings that validation gives them.

        Raises:
            ProviderFailure: A provider call failed.
        """
        panel = JudgePanel(
            {seat.role: self._cache(seat.candidate, seat.replicate) for seat in seats},
            self._config.validation.judge_prompt,
        )
        glossary = self._config.glossary.load()
        ballots = []
        for pair in pairs:
            flags = check_pair(
                pair, self._config.translation_rules, glossary, images_root=self._config.validation.images_root
            )
            warnings = [flag for flag in flags if flag.severity == "warning"]
            votes = await panel.evaluate(pair, glossary, warnings)
            self._check_votes(votes)
            ballots.append(votes)
        return ballots

    def _cache(self, candidate: CandidateModel, replicate: str = "") -> CachedModel:
        return CachedModel(self._models[candidate.name], self._store, replicate=replicate)

    @staticmethod
    def _check_votes(votes: Sequence[JudgeVote]) -> None:
        for vote in votes:
            if vote.status == "error":
                raise ProviderFailure(f"{vote.model}: {vote.error}")
