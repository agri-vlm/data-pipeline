"""Dataset and selection HTTP contracts."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


class SampleCount(BaseModel):
    crop: str
    disease: str
    question_type: str
    split: str
    pairs: int


class PreviewPair(BaseModel):
    pair_id: str
    question_english: str
    answer_english: str
    split: str


class DatasetPair(PreviewPair):
    question_type: str
    crop: str
    disease: str


class DatasetSummary(BaseModel):
    dataset_id: str
    name: str | None
    total_pairs: int
    eligible_pairs: int
    images: int
    groups: int
    splits: dict[str, int]
    crops: list[str]
    question_types: list[str]
    sample_pairs: list[DatasetPair]
    distribution: list[SampleCount]


class DatasetUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class DeletedDataset(BaseModel):
    dataset_id: str
    selection_ids: list[str]


class SelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dataset_id: str = Field(pattern="^[0-9a-f]{64}$")
    sample_size: int
    seed: int
    method: Literal["random", "stratified", "all"]
    splits: list[Literal["train", "validation", "test"]] = []
    crops: list[str] = []
    question_types: list[str] = []

    @model_validator(mode="after")
    def validate_size(self) -> "SelectionRequest":
        if self.method != "all" and self.sample_size < 1:
            raise ValueError("Sample size must be positive")
        return self


class SelectionSummary(BaseModel):
    selection_id: str
    dataset_id: str
    eligible_pairs: int
    selected_pairs: int
    groups: int
    preview: list[PreviewPair]
