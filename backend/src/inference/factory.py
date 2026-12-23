"""Builds the cached model client of a pipeline role from its "<provider>/<model-id>" settings.

The provider adapter comes from `PROVIDERS` and is wrapped by src/inference/cache.py.
Stages receive a `TextModel` and never see a provider name. The lifespan in src/main.py calls this once per role.
"""

from collections.abc import Callable, Mapping

from pydantic import SecretStr

from src.inference.cache import CachedTextModel
from src.inference.llm import ModelSettings
from src.inference.openai import build_openai_model
from src.inference.text_model import TextModel

# A builder receives the model ID, settings and API key, and raises ValueError when it cannot use one of them.
PROVIDERS: dict[str, Callable[[str, ModelSettings, SecretStr | None], TextModel]] = {"openai": build_openai_model}


def build_text_model(settings: ModelSettings, api_keys: Mapping[str, SecretStr | None]) -> TextModel:
    """Builds the provider adapter named by `settings.model` and wraps it in the cache.

    Args:
        settings: Model settings of one role.
        api_keys: API key per provider name.

    Returns:
        The cached model client.

    Raises:
        ValueError: The model name is malformed, the provider is unknown, or the adapter rejects a setting or its key.
    """
    provider, _, model_id = settings.model.partition("/")
    if not provider or not model_id:
        raise ValueError(f"model must be '<provider>/<model-id>', got '{settings.model}'")
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider '{provider}'")
    return CachedTextModel(PROVIDERS[provider](model_id, settings, api_keys.get(provider)), settings)
