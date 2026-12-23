"""Per-role model settings and the registry of provider adapters that src/inference/factory.py builds from."""

from collections.abc import Callable

from pydantic import BaseModel, ConfigDict

from src.inference.text_model import TextModel


class ModelSettings(BaseModel):
    """Settings of one pipeline role; `model` is "<provider>/<model-id>"."""

    # Frozen keeps instances hashable for the cache key; forbidding extras turns a misspelled setting into an error.
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    base_url: str | None = None
    effort: str | None = None
    priority: str | None = None


# A builder receives the model ID and settings, and raises ValueError for a setting it does not support.
PROVIDERS: dict[str, Callable[[str, ModelSettings], TextModel]] = {}
