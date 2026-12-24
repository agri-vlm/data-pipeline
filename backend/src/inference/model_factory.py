"""Builds the Pydantic AI model of each pipeline role from the pipeline config."""

from collections.abc import Mapping
from typing import Any

from pydantic import SecretStr
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIResponsesModel, OpenAIResponsesModelSettings
from pydantic_ai.providers.openai import OpenAIProvider

from src.app_config import ProviderConfig, RoleModelConfig


def build_models(
    provider_configs: Mapping[str, ProviderConfig],
    role_configs: Mapping[str, RoleModelConfig],
    openai_api_key: SecretStr | None = None,
) -> dict[str, Model]:
    """Builds the model of each role on one shared OpenAI client; a role's settings override the provider's.

    Raises:
        ValueError: A provider is not OpenAI, a model name is malformed, a setting is unknown, or a role has no
            `providers.openai` section or API key to use.
    """
    for name, config in provider_configs.items():
        if name != "openai":
            raise ValueError(f"providers.{name}: unsupported provider")
        _check_openai_settings(f"providers.{name}", config.settings)

    if not role_configs:
        return {}
    if "openai" not in provider_configs:
        raise ValueError("providers.openai: missing, but models use it")
    if not openai_api_key:
        raise ValueError("providers.openai: OPENAI_API_KEY is not set")

    openai_config = provider_configs["openai"]
    provider = OpenAIProvider(base_url=openai_config.base_url, api_key=openai_api_key.get_secret_value())
    models = {}
    for role, config in role_configs.items():
        provider_name, _, model_id = config.model.partition(":")
        if provider_name != "openai" or not model_id:
            raise ValueError(f"models.{role}: model must be 'openai:<model-id>', got '{config.model}'")
        _check_openai_settings(f"models.{role}", config.settings)
        settings = openai_config.settings | config.settings
        models[role] = OpenAIResponsesModel(model_id, provider=provider, settings=settings)
    return models


def _check_openai_settings(location: str, settings: Mapping[str, Any]) -> None:
    # Pydantic AI ignores a setting it does not know, so a misspelled name would otherwise go unnoticed.
    unknown_names = settings.keys() - OpenAIResponsesModelSettings.__optional_keys__
    if unknown_names:
        raise ValueError(f"{location}: unknown settings: {', '.join(sorted(unknown_names))}")
