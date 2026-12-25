"""Settings of the calibration module: candidate models, sample plan, thresholds and their combinations."""

from itertools import combinations
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

# `Combination.name` joins labels with "_" and can serve as a run ID, so a label has no "_" and is short.
Label = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9-]+$", max_length=30)]
ModelName = Annotated[str, StringConstraints(pattern=r"^[^:\s]+:\S+$")]
Share = Annotated[float, Field(ge=0, le=1)]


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
    thresholds: CalibrationThresholds

    @model_validator(mode="after")
    def _check_candidates(self) -> "CalibrationSettings":
        for candidates in (self.translators, self.judges):
            names = [candidate.name for candidate in candidates]
            if duplicates := sorted({name for name in names if names.count(name) > 1}):
                raise ValueError(f"Duplicate candidate names: {', '.join(duplicates)}")
        # A name may appear in several places, but then it must mean the same candidate in every report.
        known: dict[str, CandidateModel] = {}
        for candidate in self._collect_candidates():
            if known.setdefault(candidate.name, candidate) != candidate:
                raise ValueError(f"Candidate name {candidate.name} has two different definitions")
        refinement = (self.refinement_models.translator, *self.refinement_models.judges)
        if len({candidate.model for candidate in refinement}) != len(refinement):
            raise ValueError("refinement_models needs four different models")
        if not self.list_combinations():
            raise ValueError("The candidates give no combination of one translator and three other judge models")
        return self

    def list_combinations(self) -> list[Combination]:
        """Every translator with every set of three judges, where all four use different models."""
        return [
            Combination(translator=translator, judges=judges)
            for translator in self.translators
            for judges in combinations(self.judges, 3)
            if len({candidate.model for candidate in (translator, *judges)}) == 4
        ]

    def list_candidates(self) -> list[CandidateModel]:
        """Every candidate of every section, once for each name."""
        return list({candidate.name: candidate for candidate in self._collect_candidates()}.values())

    def _collect_candidates(self) -> list[CandidateModel]:
        combinations_in_use = (self.baseline, self.refinement_models)
        return [
            *self.translators,
            *self.judges,
            *(c for combination in combinations_in_use for c in (combination.translator, *combination.judges)),
        ]
