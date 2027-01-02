"""Public pipeline capabilities for the review console."""

from pydantic import BaseModel


class Capabilities(BaseModel):
    dry_run: bool
    calibration: bool
    production: bool
    batch_delivery: bool
    # Names the config sections that block dry_run, so the console can say what to fix.
    dry_run_reason: str | None = None


class PipelineStatus(BaseModel):
    api_version: str
    active_policy_version: str | None
    capabilities: Capabilities
