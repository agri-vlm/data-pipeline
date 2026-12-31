"""Contracts for the review queue and translation decisions."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

from src.identifiers import generate_uuid7
from src.translation.schema import Text, VietnamesePair
from src.validation.schema import PairVerdict, PersistedRuleFlag

Priority = Literal["P0", "P1", "P2"]
ReviewKind = Literal["qa_validation", "link_pair", "quarantine", "label_conflict", "qa_audit", "leakage_audit"]


class ReviewPriorities(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    blocking: Priority = "P0"
    failed_repair: Priority = "P1"
    judge: Priority = "P2"


class ReviewEvidence(BaseModel):
    pair: PairVerdict
    previous_pair: PairVerdict | None = None
    terms: dict[str, str] = Field(default_factory=dict)


class ReviewItem(BaseModel):
    review_id: UUID = Field(default_factory=generate_uuid7)
    run_id: Text
    kind: Literal["qa_validation"] = "qa_validation"
    target_ids: list[Text] = Field(min_length=1, max_length=1)
    priority: Priority
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    evidence: ReviewEvidence
    label: Literal["accepted", "rejected"] | None = None
    note: Text | None = None
    reviewer: Text | None = None
    labeled_at: datetime | None = None
    edited_pair: VietnamesePair | None = None
    rule_flags: list[PersistedRuleFlag] | None = None
    seq: int | None = Field(default=None, exclude=True)

    @computed_field
    @property
    def display_id(self) -> str | None:
        return f"REV-{self.seq:04d}" if self.seq is not None else None


class ReviewPage(BaseModel):
    items: list[ReviewItem]
    total: int
    counts_by_kind: dict[str, int]


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["accept", "edit", "reject"]
    reviewer: Text
    note: Text | None = None
    question_vietnamese: Text | None = None
    answer_vietnamese: Text | None = None

    @model_validator(mode="after")
    def check_action(self) -> "ReviewDecision":
        if self.action == "reject" and not self.note:
            raise ValueError("Give a reason for rejecting this pair.")
        if self.action == "edit":
            if not self.question_vietnamese or not self.answer_vietnamese:
                raise ValueError("Supply both the Vietnamese question and answer.")
        elif self.question_vietnamese is not None or self.answer_vietnamese is not None:
            raise ValueError("Only an edit can change the translation.")
        return self
