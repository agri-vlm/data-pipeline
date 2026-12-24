"""Builds the Pydantic AI providers and the model of each pipeline role from the pipeline config."""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIResponsesModel, OpenAIResponsesModelSettings
from pydantic_ai.providers import Provider
from pydantic_ai.providers.openai import OpenAIProvider

# Provider, model and settings class per provider name. Setting values belong in the pipeline config.
PROVIDER_CLASSES = {"openai": (OpenAIProvider, OpenAIResponsesModel, OpenAIResponsesModelSettings)}


class ProviderConfig(BaseModel):
    """Connection to one provider, and the settings every role using it starts from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)


class RoleModelConfig(BaseModel):
    """Model of one pipeline role; `model` is "<provider>:<model-id>" and `settings` override the provider's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    settings: dict[str, Any] = Field(default_factory=dict)


def build_providers(
    provider_configs: Mapping[str, ProviderConfig],
    role_configs: Mapping[str, RoleModelConfig],
    api_keys: Mapping[str, SecretStr | None],
) -> dict[str, Provider[Any]]:
    """Builds one provider, and so one shared client, per configured provider that a role uses.

    An unused provider is checked but not built, so the app starts without its API key.

    Raises:
        ValueError: A provider is unsupported, has an unknown setting, or is used without an API key.
    """
    used_names = {config.model.partition(":")[0] for config in role_configs.values()}
    providers = {}
    for name, config in provider_configs.items():
        if name not in PROVIDER_CLASSES:
            raise ValueError(f"providers.{name}: unsupported provider")
        provider_class, _, _ = PROVIDER_CLASSES[name]
        _check_setting_names(f"providers.{name}", name, config.settings)
        if name not in used_names:
            continue
        api_key = api_keys.get(name)
        if not api_key:
            raise ValueError(f"providers.{name}: {name.upper()}_API_KEY is not set")
        providers[name] = provider_class(base_url=config.base_url, api_key=api_key.get_secret_value())
    return providers


def build_models(
    provider_configs: Mapping[str, ProviderConfig],
    role_configs: Mapping[str, RoleModelConfig],
    providers: Mapping[str, Provider[Any]],
) -> dict[str, Model]:
    """Builds the model of each role on the shared provider, with the role's settings over the provider's.

    Raises:
        ValueError: A model name is malformed, its provider is not configured, or a setting is unknown.
    """
    models = {}
    for role, config in role_configs.items():
        location = f"models.{role}"
        provider_name, _, model_id = config.model.partition(":")
        if not provider_name or not model_id:
            raise ValueError(f"{location}: model must be '<provider>:<model-id>', got '{config.model}'")
        if provider_name not in providers:
            raise ValueError(f"{location}: provider '{provider_name}' is missing from providers")
        _check_setting_names(location, provider_name, config.settings)
        _, model_class, _ = PROVIDER_CLASSES[provider_name]
        settings = provider_configs[provider_name].settings | config.settings
        models[role] = model_class(model_id, provider=providers[provider_name], settings=settings)
    return models


def _check_setting_names(location: str, provider_name: str, settings: Mapping[str, Any]) -> None:
    # Pydantic AI ignores a setting it does not know, so a misspelled name would otherwise go unnoticed.
    _, _, settings_class = PROVIDER_CLASSES[provider_name]
    unknown_names = settings.keys() - settings_class.__optional_keys__
    if unknown_names:
        raise ValueError(f"{location}: unknown settings: {', '.join(sorted(unknown_names))}")
