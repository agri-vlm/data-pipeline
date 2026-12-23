"""Builds the cached model client of a pipeline role from its "<provider>/<model-id>" settings.

The provider adapter comes from the registry in src/inference/llm.py and is wrapped by src/inference/cache.py.
Stages receive a `TextModel` and never see a provider name. The lifespan in src/main.py calls this once per role.
"""

from src.inference.cache import CachedTextModel
from src.inference.llm import PROVIDERS, ModelSettings
from src.inference.text_model import TextModel


def build_text_model(settings: ModelSettings) -> TextModel:
    """Builds the provider adapter named by `settings.model` and wraps it in the cache.

    Args:
        settings: Model settings of one role.

    Returns:
        The cached model client.

    Raises:
        ValueError: The model name is malformed, the provider is unknown, or the adapter rejects a setting.
    """
    provider, _, model_id = settings.model.partition("/")
    if not provider or not model_id:
        raise ValueError(f"model must be '<provider>/<model-id>', got '{settings.model}'")
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider '{provider}'")
    return CachedTextModel(PROVIDERS[provider](model_id, settings), settings)
