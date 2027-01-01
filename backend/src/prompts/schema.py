"""Request and response models of the prompts API."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PromptKind = Literal["translation", "validation"]
PromptOrigin = Literal["yaml", "run", "calibration", "locked", "console"]
DiffOp = Literal["equal", "add", "remove"]


class RateSummary(BaseModel):
    """A numerator/denominator pair with its ratio computed on read."""

    numerator: int
    denominator: int
    value: float | None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> "RateSummary | None":
        if not isinstance(raw, Mapping):
            return None
        numerator, denominator = raw.get("numerator", 0), raw.get("denominator", 0)
        if (
            isinstance(numerator, bool)
            or isinstance(denominator, bool)
            or not isinstance(numerator, int)
            or not isinstance(denominator, int)
        ):
            return None
        return cls(
            numerator=numerator,
            denominator=denominator,
            value=(numerator / denominator) if denominator else None,
        )


class PromptVersionSummary(BaseModel):
    version: int
    sha256: str
    note: str | None = None
    origins: list[PromptOrigin] = Field(default_factory=list)
    is_active: bool
    is_yaml: bool
    is_production: bool


class PromptFamily(BaseModel):
    active_version: int | None = None
    versions: list[PromptVersionSummary] = Field(default_factory=list)


class ProductionPolicyStatus(BaseModel):
    active: bool
    policy_version: str | None = None
    calibration_run_id: str | None = None
    ineligible_reason: str | None = None


class LockedPolicySummary(BaseModel):
    calibration_run_id: str
    policy_version: str | None = None
    eligible: bool
    ineligible_reason: str | None = None
    final_metrics: dict[str, Any] | None = None
    translation_version: int | None = None
    validation_version: int | None = None


class PromptsOverview(BaseModel):
    translation: PromptFamily
    validation: PromptFamily
    production: ProductionPolicyStatus
    locked_policies: list[LockedPolicySummary] = Field(default_factory=list)


class CreatePromptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str
    note: str | None = Field(default=None, max_length=240)
    activate: bool = False

    @field_validator("content")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Prompt content cannot be blank")
        return stripped

    @field_validator("note")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class ActivatePromptsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    translation_version: int | None = Field(default=None, ge=1)
    validation_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _at_least_one(self) -> "ActivatePromptsInput":
        if self.translation_version is None and self.validation_version is None:
            raise ValueError("Choose at least one of translation_version or validation_version")
        return self


class ActivateProductionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calibration_run_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=64)


class DiffLine(BaseModel):
    op: DiffOp
    text: str


class PromptDiffResponse(BaseModel):
    lines: list[DiffLine]
    added: int
    removed: int


class RunPromptRef(BaseModel):
    version: int
    sha256: str


class RunPromptLinks(BaseModel):
    translation: RunPromptRef
    validation: RunPromptRef


class TranslationRefineMetric(BaseModel):
    run_id: str
    round: int
    error_rate: RateSummary | None = None
    reason: str | None = None
    pairs: int
    translator_model: str | None = None
    paired_validation_version: int | None = None
    passed: bool


class TranslationEvaluationMetric(BaseModel):
    run_id: str
    phase: str
    name: str
    combination: str | None = None
    is_baseline: bool = False
    rejection: str | None = None
    translation_errors: RateSummary | None = None
    repair_success: RateSummary | None = None
    missed_errors: RateSummary | None = None
    human: RateSummary | None = None
    cost_per_pair: float | None = None
    latency_per_pair: float | None = None
    paired_validation_version: int | None = None
    policy_version: str | None = None


class JudgeMetric(BaseModel):
    judge: str
    recall: RateSummary | None = None
    precision: RateSummary | None = None


class PlantedMetric(BaseModel):
    judge: str
    kind: str
    recall: RateSummary | None = None


class ValidationRefineMetric(BaseModel):
    run_id: str
    round: int
    kappa: float | None = None
    raw_agreement: float | None = None
    items: int | None = None
    excluded_items: int | None = None
    planted_caught: RateSummary | None = None
    judge_models: list[str] = Field(default_factory=list)
    paired_translation_version: int | None = None
    passed: bool


class ValidationEvaluationMetric(BaseModel):
    run_id: str
    phase: str
    name: str
    combination: str | None = None
    is_baseline: bool = False
    rejection: str | None = None
    recall: RateSummary | None = None
    recall_bound: float | None = None
    precision: RateSummary | None = None
    missed_errors: RateSummary | None = None
    missed_bound: float | None = None
    human: RateSummary | None = None
    judges: list[JudgeMetric] = Field(default_factory=list)
    planted: list[PlantedMetric] = Field(default_factory=list)
    paired_translation_version: int | None = None
    policy_version: str | None = None


class PromptRunMetric(BaseModel):
    run_id: str
    mode: str
    status: str
    started_at: datetime | None = None
    dataset_id: str
    selection_id: str
    total_pairs: int
    validated: int
    policy_version: str | None = None
    counts_by_status: dict[str, int] = Field(default_factory=dict)
    model: str | None = None
    paired_version: int | None = None


class PromptVersionDetail(PromptVersionSummary):
    content: str
    translation_refine_metrics: list[TranslationRefineMetric] = Field(default_factory=list)
    translation_evaluation_metrics: list[TranslationEvaluationMetric] = Field(default_factory=list)
    validation_refine_metrics: list[ValidationRefineMetric] = Field(default_factory=list)
    validation_evaluation_metrics: list[ValidationEvaluationMetric] = Field(default_factory=list)
    runs: list[PromptRunMetric] = Field(default_factory=list)
