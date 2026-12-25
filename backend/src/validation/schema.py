"""Request, response, settings and persisted verdict models for validation."""

from dataclasses import asdict, is_dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from src.translation.schema import TranslatedPair

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
RuleField = Literal["input", "question", "answer", "pair"]
RuleSeverity = Literal["blocking", "warning"]


class VerdictRoute(StrEnum):
    PASS = "PASS"
    REPAIR = "REPAIR"
    HUMAN = "HUMAN"


class VerdictStatus(StrEnum):
    PASS = "pass"
    REPAIR = "repair"
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class JudgeVote(BaseModel):
    """One judge's structured vote or failure outcome for a pair."""

    model_config = ConfigDict(extra="forbid")

    role: Text
    model: Text
    status: Literal["valid", "invalid", "error"]
    vote: Literal["pass", "fail"] | None = None
    reason: Text | None = None
    correction: Text | None = None
    error: Text | None = None

    @model_validator(mode="after")
    def _check_status_fields(self) -> "JudgeVote":
        if self.status == "valid":
            if self.vote is None or self.reason is None or self.error is not None:
                raise ValueError("A valid vote requires vote and reason, and must not have error")
        elif self.error is None or self.vote is not None:
            raise ValueError("An invalid or error vote requires error and must not have vote")
        return self


class PersistedRuleFlag(BaseModel):
    """Serializable deterministic rule flag compatible with both old and extended RuleFlag."""

    model_config = ConfigDict(extra="forbid")

    rule: Text
    details: tuple[str, ...]
    severity: RuleSeverity = "blocking"
    field: RuleField = "pair"

    @classmethod
    def from_rule_flag(cls, flag: Any, field: RuleField | None = None) -> "PersistedRuleFlag":
        """Convert a RuleFlag dataclass or mapping into a validated PersistedRuleFlag."""
        data = asdict(flag) if is_dataclass(flag) and not isinstance(flag, type) else dict(flag)
        if field is not None:
            data["field"] = field
        return cls.model_validate(data)


class PairVerdict(TranslatedPair):
    """Persisted validation outcome for one pair attempt."""

    policy_version: Text
    rule_flags: list[PersistedRuleFlag]
    judges_skipped: bool
    judge_votes: list[JudgeVote]
    route: VerdictRoute
    status: VerdictStatus
    validation_feedback: Text | None = None

    @model_validator(mode="after")
    def _check_skipped_judges(self) -> "PairVerdict":
        if self.judges_skipped and self.judge_votes:
            raise ValueError("judge_votes must be empty when judges_skipped is True")
        return self


class ValidationSettings(BaseModel):
    """The `validation` section of the pipeline YAML config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_version: Text
    judge_roles: tuple[Text, ...] = Field(min_length=1)
    judge_prompt: Text
    min_pass_votes: int | None = Field(default=None, ge=1)
    allow_same_model_as_translation: bool = False
    images_root: Path | None = None

    @model_validator(mode="after")
    def _check_judges(self) -> "ValidationSettings":
        if len(set(self.judge_roles)) != len(self.judge_roles):
            raise ValueError("Duplicate judge roles are not allowed")
        if self.min_pass_votes is not None and self.min_pass_votes > len(self.judge_roles):
            raise ValueError("min_pass_votes must not exceed the number of judge roles")
        return self


class ValidationRequest(BaseModel):
    """Select pairs from one translated batch to validate."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=128)
    batch_id: Text
    pair_ids: list[Text] | None = Field(default=None, min_length=1)
    auto_repair: bool = True

    @model_validator(mode="after")
    def _check_pair_ids(self) -> "ValidationRequest":
        if self.pair_ids is not None and len(set(self.pair_ids)) != len(self.pair_ids):
            raise ValueError("Duplicate pair IDs")
        return self


class ValidationSummary(BaseModel):
    """Summary of one validation call, counting each pair by its latest attempt."""

    run_id: Text
    batch_id: Text
    total_pairs: int
    counts_by_status: dict[VerdictStatus, int]
    verdicts: list[PairVerdict]
