"""HTTP contracts and durable run checkpoints."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.identifiers import generate_uuid7
from src.inference.metered_model import ModelUsage

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=128)]


class RunIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: Identifier
    selection_id: Identifier
    mode: Literal["dry_run", "production"]


class RunRequest(RunIdentity):
    run_id: Identifier = Field(default_factory=lambda: f"run_{generate_uuid7()}")
    processing_size: int = Field(gt=0, strict=True)
    auto_repair: bool = Field(strict=True)
    delivery: Literal["live", "batch"] = "live"


class PendingBatchesSummary(BaseModel):
    """The provider batches of a run that still wait for a result, read from the run folder."""

    count: int
    oldest_created_at: datetime | None = None
    phase: str | None = None


class RunSummary(RunIdentity):
    status: Literal["running", "completed", "failed", "cancelled"] = "running"
    started_at: datetime | None = None
    dataset_id: str | None = None
    total_pairs: int
    processing_size: int | None = Field(default=None, gt=0)
    translated: int = 0
    validated: int = 0
    counts_by_status: dict[str, int] = Field(default_factory=dict)
    error: str | None = None
    # Null in a run from before the API counted tokens.
    usage: list[ModelUsage] | None = None
    policy_version: str | None
    delivery: Literal["live", "batch"] = "live"
    pending_batches: PendingBatchesSummary | None = None


class RunCheckpoint(BaseModel):
    request: RunRequest
    summary: RunSummary
    dataset_id: str
    source: Path
    pair_ids: list[str] = Field(min_length=1)
    # Model name -> cache keys of the responses whose usage the summary already counts.
    # Kept here, not in RunSummary.usage, so the public HTTP response stays small.
    metered_cache_keys: dict[str, set[str]] = Field(default_factory=dict)
