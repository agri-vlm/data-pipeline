"""Per-role model settings, read from the `models` section of the pipeline config."""

from pydantic import BaseModel, ConfigDict


class ModelSettings(BaseModel):
    """Settings of one pipeline role; `model` is "<provider>/<model-id>"."""

    # Frozen keeps instances hashable for the cache key; forbidding extras turns a misspelled setting into an error.
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    base_url: str | None = None
    effort: str | None = None
    priority: str | None = None
