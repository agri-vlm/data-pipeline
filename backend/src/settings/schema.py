"""Request and response models for the model settings API."""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl, SecretStr, StringConstraints
from pydantic_ai.settings import ThinkingLevel

from src.inference.metered_model import ModelPrice


def _check_url(value: str) -> str:
    """Refuse an invalid URL but keep the text, because a key is bound to the exact base URL."""
    HttpUrl(value)
    # HttpUrl drops a tab or a line break, but the provider client refuses it.
    if not value.isprintable():
        raise ValueError("The URL has an invalid character")
    return value


BaseUrl = Annotated[str, StringConstraints(strip_whitespace=True), AfterValidator(_check_url)]
ApiKey = Annotated[SecretStr, Field(min_length=1)]


class ProviderInput(BaseModel):
    """One provider in a save request. The key never appears in a response."""

    model_config = ConfigDict(extra="forbid")

    name: str
    base_url: BaseUrl | None
    api_key: ApiKey | None = None


class RoleSettings(BaseModel):
    """One role, configured or not. A null model means the role is not configured."""

    model_config = ConfigDict(extra="forbid")

    role: str
    model: str | None
    thinking: ThinkingLevel | None


class ModelsSettingsInput(BaseModel):
    """A whole settings save. It replaces every saved value."""

    model_config = ConfigDict(extra="forbid")

    providers: list[ProviderInput]
    roles: list[RoleSettings]
    prices: dict[str, ModelPrice]
    confirm_policy_loss: bool


class ModelCheckInput(BaseModel):
    """One provider to ask for its models. The key never appears in a response."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    base_url: BaseUrl | None
    api_key: ApiKey | None = None


class ProviderSettings(BaseModel):
    """One supported provider as the console shows it."""

    name: str
    base_url: str | None
    key_source: Literal["saved", "environment"] | None


class ModelsSettings(BaseModel):
    """The effective model settings, the same shape for GET and for a save response."""

    providers: list[ProviderSettings]
    roles: list[RoleSettings]
    prices: dict[str, ModelPrice]
    override: Literal["none", "active", "stale"]
    active_policy_version: str | None


class ModelCheckResult(BaseModel):
    """The model names one provider answered with."""

    models: list[str]
