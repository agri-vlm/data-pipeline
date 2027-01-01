"""Settings, internal records and HTTP contracts for the blind audit."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator

GraderName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class AuditGroupSettings(BaseModel):
    """The ceiling and sample size of one audit group."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ceiling: float = Field(gt=0, lt=1)
    sample_size: int = Field(ge=1)


class AuditSettings(BaseModel):
    """The `audit` section of the pipeline YAML config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    confidence: float = Field(gt=0, lt=1)
    group_1: AuditGroupSettings
    group_2: AuditGroupSettings
    double_graded_share: float = Field(ge=0, le=1)
    max_samples: int = Field(ge=1)


class AuditPair(BaseModel):
    """One pair that the gate offers for audit, with its effective Vietnamese text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pair_id: str
    group: Literal[1, 2]
    accepted: bool
    question_english: str
    answer_english: str
    question_vietnamese: str
    answer_vietnamese: str
    image_id: str
    image_reference: str


class AuditSample(BaseModel):
    """The saved drawing of one run: settings snapshot, group sizes and text hash."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    batch_id: str
    mode: Literal["dry_run", "production"]
    settings: AuditSettings
    group_1_size: int
    group_2_size: int
    pairs_sha256: str
    created_at: datetime


class AuditItem(BaseModel):
    """One required grade of a sampled pair."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: UUID
    run_id: str
    pair_id: str
    group: Literal[1, 2]
    question_english: str
    answer_english: str
    question_vietnamese: str
    answer_vietnamese: str
    image_id: str
    image_reference: str
    grader: str | None = None
    grader_key: str | None = None
    has_error: bool | None = None
    note: str | None = None
    graded_at: datetime | None = None


class AuditGrade(BaseModel):
    """One grade that a grader submits for an audit item."""

    model_config = ConfigDict(extra="forbid")

    grader: GraderName
    has_error: StrictBool
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None = None

    @field_validator("note")
    @classmethod
    def _empty_note_becomes_none(cls, value: str | None) -> str | None:
        return value or None


class AuditProgress(BaseModel):
    """The saved and required grade counts of one sample."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    graded: int
    total: int


class OpenAudit(BaseModel):
    """One sample that still waits for grades, listed for graders."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    batch_id: str
    mode: Literal["dry_run", "production"]
    created_at: datetime
    progress: AuditProgress


class AuditItemView(BaseModel):
    """The blind view of one audit item: texts only, no group, pair ID or image ID."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: UUID
    question_english: str
    answer_english: str
    question_vietnamese: str
    answer_vietnamese: str


class AuditAssignment(BaseModel):
    """The next item for a grader, or None when none is left for them.

    `waiting_for_others` is None while an item is on offer. Its change after a grade would show that the pair
    needs a second grade.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    item: AuditItemView | None
    progress: AuditProgress
    waiting_for_others: int | None
