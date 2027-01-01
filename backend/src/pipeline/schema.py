"""Public pipeline capabilities for the review console."""

from pydantic import BaseModel


class Capabilities(BaseModel):
    dry_run: bool
    calibration: bool
    production: bool
    batch_delivery: bool


class PipelineStatus(BaseModel):
    api_version: str
    active_policy_version: str | None
    capabilities: Capabilities
