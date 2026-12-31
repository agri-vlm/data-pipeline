"""HTTP contracts for staging files and publishing source revisions."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from src.ingestion.profiler import SourceProfile

_SEGMENT = r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}"
Identifier = Annotated[str, StringConstraints(pattern=rf"^{_SEGMENT}$")]
SourceKey = Annotated[str, StringConstraints(pattern=rf"^{_SEGMENT}/{_SEGMENT}$")]
UploadIds = Annotated[list[UUID], Field(min_length=1)]


class Upload(BaseModel):
    upload_id: UUID
    filename: str
    size: int


class ProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    upload_ids: UploadIds


class Profile(BaseModel):
    tables: list[SourceProfile]
    fields: list[str]
    image_count: int


class SourceSettings(ProfileRequest):
    source_type: Literal["raw", "qa_only", "published", "field_photos", "extra_qa"] = "raw"
    license: str | None = None
    provenance: str | None = None
    notes: Annotated[str, StringConstraints(max_length=2000)] | None = None
    image_source: SourceKey | None = None
    train_only: bool = False
    image_verification: bool = False

    @field_validator("notes")
    @classmethod
    def normalize_notes(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Identifier
    revision: Identifier


class Source(SourceSettings):
    name: Identifier
    revision: Identifier
    uploads: list[Upload]
    status: Literal["READY", "INGESTED", "INGESTING", "FAILED"]
    ingested_at: datetime | None = None
    image_count: int = 0
    issues: list[str] = Field(default_factory=list)
    run_id: UUID | None = None
    verification_status: Literal["NOT_REQUESTED", "PENDING", "RUNNING", "VERIFIED", "FAILED"] = "NOT_REQUESTED"
    verification_issues: list[str] = Field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.name}/{self.revision}"


class SilverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table: str
    columns: dict[str, str]
    metadata_source: SourceKey | None = None
    metadata_table: str | None = Field(default=None, min_length=1)
    metadata_columns: dict[str, str] = Field(default_factory=dict)
    qa_key: str | None = Field(default=None, min_length=1)
    metadata_key: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def validate_join(self) -> Self:
        if (self.qa_key is None) != (self.metadata_key is None):
            raise ValueError("Choose both join columns.")
        if self.metadata_table is None:
            if self.metadata_source or self.metadata_columns or self.qa_key:
                raise ValueError("Choose a metadata table for this join.")
        elif self.qa_key is None:
            # Older requests and saved results joined on the mapped image IDs.
            self.qa_key = self.columns.get("image_id")
            self.metadata_key = self.metadata_columns.get("image_id")
            if not self.qa_key or not self.metadata_key:
                raise ValueError("Choose both join columns or map image_id in both tables.")
        return self


class SilverResult(SilverRequest):
    run_id: UUID
    source: SourceKey
    created_at: datetime
    accepted_count: int
    quarantine_count: int
    quarantine_sample: list[dict]
    sample: list[dict]
    dataset_id: str | None = None
    license: str | None = None

    @model_validator(mode="after")
    def pin_metadata_source(self) -> Self:
        if self.metadata_table and not self.metadata_source:
            self.metadata_source = self.source
        return self


class CurationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    license: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    rights_confirmed: Literal[True]


class DeletedSource(BaseModel):
    name: Identifier
    revision: Identifier
    silver_run_ids: list[UUID]
