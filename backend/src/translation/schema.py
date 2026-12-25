"""Translation inputs, structured model output and persisted pairs."""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class TranslationSettings(BaseModel):
    """Locked policy and joined English input for the translation stage."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    source: Path
    policy_version: Text
    prompt: Text


class TranslationRequest(BaseModel):
    """Select a batch or repair one previously translated pair."""

    model_config = ConfigDict(extra="forbid")
    run_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=128)
    batch_id: Text
    pair_ids: list[Text] = Field(min_length=1)
    repair_feedback: Text | None = None

    @model_validator(mode="after")
    def check_selection(self) -> "TranslationRequest":
        if len(set(self.pair_ids)) != len(self.pair_ids):
            raise ValueError("Duplicate pair IDs")
        if self.repair_feedback and len(self.pair_ids) != 1:
            raise ValueError("Repair selects exactly one pair")
        return self


class ImageLabels(BaseModel):
    crop: Text
    disease: Text
    category: Text
    severity: Text


class CuratedPair(BaseModel):
    pair_id: Text
    image_id: Text
    image_reference: Text
    group_id: Text
    split: Literal["train", "validation", "test", "held"]
    question_type: Text
    question_english: Text
    answer_english: Text
    labels: ImageLabels


class VietnamesePair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_vietnamese: Text
    answer_vietnamese: Text


class TranslatedPair(CuratedPair, VietnamesePair):
    run_id: Text
    batch_id: Text
    attempt: Literal[1, 2]
    repair_feedback: Text | None = None
