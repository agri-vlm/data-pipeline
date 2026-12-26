"""Runs one combination on given pairs through the unchanged translation and validation services."""

import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model

from src.calibration.schema import CandidateModel, Combination
from src.inference.cached_model import CachedModel, ResponseStore
from src.translation.glossary import GlossarySettings
from src.translation.schema import TranslatedPair, TranslationRequest, TranslationSettings
from src.translation.service import TranslationService
from src.validation.judges import JudgePanel
from src.validation.rules import TranslationRuleSettings, check_pair
from src.validation.schema import JudgeVote, PairVerdict, ValidationRequest, ValidationSettings
from src.validation.service import build_validation_service

JUDGE_ROLES = ("judge_a", "judge_b", "judge_c")
_BATCH_ID = "calibration"


class ProviderFailure(Exception):
    """A provider call failed, so the results would not show what the models do."""


class InvalidTranslation(Exception):
    """A translator returned output that is not a translation."""


class RunCleanupError(Exception):
    """The run folder could contain old attempts that would hide model calls."""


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
        self,
        models: Mapping[str, Model],
        store: ResponseStore,
        translation: TranslationSettings,
        validation: ValidationSettings,
        rules: TranslationRuleSettings,
        glossary: GlossarySettings,
        judge_ranks: Mapping[str, int],
    ) -> None:
        self._models = models
        self._store = store
        self._translation = translation
        self._validation = validation
        self._rules = rules
        self._glossary = glossary
        self._judge_ranks = judge_ranks

    def seat_judges(self, judges: Sequence[CandidateModel]) -> list[Judge]:
        """Give each judge a role and a replicate that no other judge of the combination has."""
        seats: list[Judge] = []
        for role, candidate in zip(JUDGE_ROLES, judges, strict=True):
            earlier = sum(seat.candidate.name == candidate.name for seat in seats)
            label = f"{candidate.name}#{earlier + 1}" if earlier else candidate.name
            seats.append(Judge(role, label, self._build_replicate(candidate, earlier), candidate))
        return seats

    def _build_replicate(self, candidate: CandidateModel, earlier: int) -> str:
        # The first judge of a model has no replicate, so that all combinations share its votes.
        rank = self._judge_ranks[candidate.name]
        if rank:
            return f"{rank}.{earlier + 1}"
        return str(earlier + 1) if earlier else ""

    async def run(
        self, combination: Combination, min_pass_votes: int, pair_ids: Sequence[str], directory: Path, run_id: str
    ) -> CombinationRun:
        """Translate, validate and repair the pairs in an empty folder.

        Raises:
            ProviderFailure: A provider call failed. Paid responses stay in the store.
            InvalidTranslation: The translator returned invalid output.
        """
        translator = self._cache(combination.translator)
        seats = self.seat_judges(combination.judges)
        judge_models = {seat.role: self._cache(seat.candidate, seat.replicate) for seat in seats}
        service = self._build_translation_service(translator, directory, run_id)
        settings = self._validation.model_copy(
            update={
                "judge_roles": JUDGE_ROLES,
                "min_pass_votes": min_pass_votes,
                "allow_same_model_as_translation": any(
                    judge.model == combination.translator.model for judge in combination.judges
                ),
            }
        )
        validation = build_validation_service(
            settings,
            self._rules,
            self._glossary,
            {"translation": translator, **judge_models},
            directory,
            translation_service=service,
        )
        await self._translate_pairs(service, pair_ids, run_id)
        try:
            summary = await validation.validate(ValidationRequest(run_id=run_id, batch_id=_BATCH_ID))
        except ModelAPIError as error:
            raise ProviderFailure(str(error)) from error
        except UnexpectedModelBehavior as error:
            raise InvalidTranslation(str(error)) from error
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

    async def translate(
        self, translator: CandidateModel, pair_ids: Sequence[str], directory: Path, run_id: str
    ) -> list[TranslatedPair]:
        """Translate the pairs once in an empty folder, without validation."""
        service = self._build_translation_service(self._cache(translator), directory, run_id)
        return await self._translate_pairs(service, pair_ids, run_id)

    async def vote(self, seats: Sequence[Judge], pairs: Sequence[TranslatedPair]) -> list[list[JudgeVote]]:
        """Collect the votes of the judges on each pair, with the warnings that validation gives them.

        Raises:
            ProviderFailure: A provider call failed.
        """
        panel = JudgePanel(
            {seat.role: self._cache(seat.candidate, seat.replicate) for seat in seats}, self._validation.judge_prompt
        )
        glossary = self._glossary.load()
        ballots = []
        for pair in pairs:
            flags = check_pair(pair, self._rules, glossary, images_root=self._validation.images_root)
            warnings = [flag for flag in flags if flag.severity == "warning"]
            votes = await panel.evaluate(pair, glossary, warnings)
            self._check_votes(votes)
            ballots.append(votes)
        return ballots

    def _cache(self, candidate: CandidateModel, replicate: str = "") -> CachedModel:
        return CachedModel(self._models[candidate.name], self._store, replicate=replicate)

    def _build_translation_service(self, model: CachedModel, directory: Path, run_id: str) -> TranslationService:
        # The services skip saved rows. An old folder would hide calls and make the cost too low.
        folder = directory / run_id
        try:
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir(parents=True)
        except OSError as error:
            raise RunCleanupError(
                f"Cannot prepare an empty folder at {folder}: {error}. Check it and retry."
            ) from error
        return TranslationService(model, self._translation, self._glossary, directory)

    @staticmethod
    async def _translate_pairs(
        service: TranslationService, pair_ids: Sequence[str], run_id: str
    ) -> list[TranslatedPair]:
        request = TranslationRequest(run_id=run_id, batch_id=_BATCH_ID, pair_ids=list(pair_ids))
        try:
            return await service.translate(request)
        except ModelAPIError as error:
            raise ProviderFailure(str(error)) from error
        except UnexpectedModelBehavior as error:
            raise InvalidTranslation(str(error)) from error

    @staticmethod
    def _check_votes(votes: Sequence[JudgeVote]) -> None:
        for vote in votes:
            if vote.status == "error":
                raise ProviderFailure(f"{vote.model}: {vote.error}")
