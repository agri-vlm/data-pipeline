"""Settings of the calibration module: candidate models, sample plan, thresholds and their combinations."""

from collections import Counter
from itertools import combinations
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from src.calibration.grading_sheet import BlindSheet, Grade
from src.inference.model_factory import RoleModelConfig
from src.validation.schema import ValidationSettings

JUDGE_ROLES = ("judge_a", "judge_b", "judge_c")

# `Combination.name` joins labels with "_" and can serve as a run ID, so a label has no "_" and is short.
Label = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9-]+$", max_length=30)]
ModelName = Annotated[str, StringConstraints(pattern=r"^[^:\s]+:\S+$")]
Share = Annotated[float, Field(ge=0, le=1)]


class CalibrationError(Exception):
    """A command cannot continue. The message says what a person must do."""


class CandidateModel(BaseModel):
    """One model with one set of settings, priced in USD per million tokens."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: Label
    model: ModelName
    settings: dict[str, Any] = Field(default_factory=dict)
    input_price: float = Field(ge=0)
    output_price: float = Field(ge=0)


class CalibrationThresholds(BaseModel):
    """Pass rules of calibration. None has a default, because a default would look like a decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agreement_floor: Share
    recall_floor: Share
    missed_error_ceiling: Share
    human_share_ceiling: Share
    recall_margin: Share
    missed_error_margin: Share
    refinement_error_ceiling: Share


class Combination(BaseModel):
    """One translator and the three judges that check its translations."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    translator: CandidateModel
    judges: tuple[CandidateModel, CandidateModel, CandidateModel]

    @property
    def name(self) -> str:
        """The translator label, then the judge labels in alphabetical order."""
        return "_".join([self.translator.name, *sorted(judge.name for judge in self.judges)])

    def build_validation_settings(self, settings: ValidationSettings, min_pass_votes: int) -> ValidationSettings:
        """Use the same judge roles and voting rules for calibration and the locked config."""
        return settings.model_copy(
            update={
                "judge_roles": JUDGE_ROLES,
                "min_pass_votes": min_pass_votes,
                "allow_same_model_as_translation": any(judge.model == self.translator.model for judge in self.judges),
            }
        )


class CalibrationSettings(BaseModel):
    """The `calibration` section of the pipeline config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    translators: tuple[CandidateModel, ...] = Field(min_length=1)
    judges: tuple[CandidateModel, ...]
    held_out_share: float = Field(gt=0, lt=1)
    fold_count: int = Field(ge=2)
    seed: int
    bootstrap_resamples: int = Field(ge=1)
    min_pass_votes_options: tuple[Literal[2, 3], ...] = Field(min_length=1)
    baseline: Combination
    refinement_models: Combination
    refinement_sample_size: int = Field(ge=1)
    # For a smoke test with too few models. Its result is no evidence for a choice of models.
    allow_same_model: bool = False
    thresholds: CalibrationThresholds

    @model_validator(mode="after")
    def _check_candidates(self) -> "CalibrationSettings":
        for candidates in (self.translators, self.judges):
            counts = Counter(candidate.name for candidate in candidates)
            if duplicates := sorted(name for name, count in counts.items() if count > 1):
                raise ValueError(f"Duplicate candidate names: {', '.join(duplicates)}")
        # A name may appear in several places, but then it must mean the same candidate in every report.
        known: dict[str, CandidateModel] = {}
        for candidate in self._collect_candidates():
            if known.setdefault(candidate.name, candidate) != candidate:
                raise ValueError(f"Candidate name {candidate.name} has two different definitions")
        if not self.allow_same_model and self._repeats_model(self.refinement_models):
            raise ValueError("refinement_models needs four different models")
        if not self.list_combinations():
            raise ValueError("The candidates give no combination of one translator and three judges")
        return self

    def list_combinations(self) -> list[Combination]:
        """Every translator with every set of three judge candidates.

        All four use different models, unless `allow_same_model` is set.
        """
        every = [
            Combination(translator=translator, judges=judges)
            for translator in self.translators
            for judges in combinations(self.judges, 3)
        ]
        return every if self.allow_same_model else [each for each in every if not self._repeats_model(each)]

    def has_repeated_models(self) -> bool:
        """Whether a combination or the refinement models use one model more than once. The baseline may."""
        return self._repeats_model(self.refinement_models) or any(map(self._repeats_model, self.list_combinations()))

    def rank_judges(self) -> dict[str, int]:
        """Number the judge candidates of each model, in config order.

        Judges with different ranks vote on their own, and a rank does not depend on the combination.
        """
        judges = (*self.judges, *self.baseline.judges, *self.refinement_models.judges)
        ranks: dict[str, int] = {}
        seen: Counter[str] = Counter()
        for candidate in judges:
            if candidate.name not in ranks:
                ranks[candidate.name] = seen[candidate.model]
                seen[candidate.model] += 1
        return ranks

    @staticmethod
    def _repeats_model(combination: Combination) -> bool:
        candidates = (combination.translator, *combination.judges)
        return len({candidate.model for candidate in candidates}) != len(candidates)

    def build_roles(self) -> dict[str, RoleModelConfig]:
        """Use candidate names as roles, separate from the production roles."""
        return {
            candidate.name: RoleModelConfig(model=candidate.model, settings=candidate.settings)
            for candidate in self.list_candidates()
        }

    def list_candidates(self) -> list[CandidateModel]:
        """Every candidate of every section, once for each name."""
        return list({candidate.name: candidate for candidate in self._collect_candidates()}.values())

    def _collect_candidates(self) -> list[CandidateModel]:
        return [
            *self.translators,
            *self.judges,
            self.baseline.translator,
            *self.baseline.judges,
            self.refinement_models.translator,
            *self.refinement_models.judges,
        ]


CalibrationStep = Literal["refine", "grid", "final"]


class GradeSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    revision: str
    grades: list[Grade] = Field(min_length=1)


class RefineRoundResult(BaseModel):
    """The result of one refinement round, with the threshold it was measured against."""

    model_config = ConfigDict(frozen=True)

    passed: bool
    kappa: float | None = None
    raw_agreement: float | None = None
    agreement_floor: float


class CalibrationRun(BaseModel):
    run_id: str
    selection_id: str | None = None
    step: CalibrationStep
    status: Literal["new", "ready", "waiting_for_grades", "failed", "locked"]
    sheet: BlindSheet | None = None
    report: str | None = None
    candidate: str | None = None
    policy_version: str | None = None
    # True when all grades are saved and the next step action calculates the result from saved responses.
    result_pending: bool = False
    round_result: RefineRoundResult | None = None
