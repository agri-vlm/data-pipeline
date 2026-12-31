"""Resolve the effective config and the API keys from the YAML and the saved files."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import SecretStr

from src.app_config import PipelineConfig
from src.inference.model_factory import PROVIDER_CLASSES, ProviderConfig, RoleModelConfig
from src.runs.policy import hash_json
from src.settings.store import SavedApiKeys, SavedModels, SettingsStore


def hash_model_sections(config: PipelineConfig) -> str:
    """Hash the parsed providers and models sections of the YAML, the parts a save can override."""
    return hash_json(config.model_dump(mode="json", include={"providers", "models"}))


def is_save_stale(yaml_config: PipelineConfig, saved: SavedModels | None) -> bool:
    """A save is stale when the YAML providers or models changed since it was written."""
    return saved is not None and saved.yaml_sha256 != hash_model_sections(yaml_config)


def resolve_effective_config(yaml_config: PipelineConfig, saved: SavedModels | None) -> PipelineConfig:
    """Apply the saved providers, roles and prices over the YAML config. A stale save changes nothing."""
    if saved is None or is_save_stale(yaml_config, saved):
        return yaml_config
    providers = dict(yaml_config.providers)
    for name, saved_provider in saved.providers.items():
        yaml_provider = providers.get(name)
        providers[name] = ProviderConfig(
            base_url=saved_provider.base_url,
            settings=yaml_provider.settings if yaml_provider else {},
        )
    models = {}
    for name, saved_role in saved.roles.items():
        if saved_role.model is None:
            continue
        settings = dict(yaml_config.models[name].settings) if name in yaml_config.models else {}
        if saved_role.thinking is None:
            settings.pop("thinking", None)
        else:
            settings["thinking"] = saved_role.thinking
        models[name] = RoleModelConfig(model=saved_role.model, settings=settings)
    return yaml_config.model_copy(
        update={"providers": providers, "models": models, "prices": yaml_config.prices | saved.prices}
    )


@dataclass(frozen=True)
class ResolvedKey:
    """The key that fits one provider's effective base URL, and where it came from."""

    secret: SecretStr | None
    source: Literal["saved", "environment"] | None


def resolve_api_keys(
    yaml_config: PipelineConfig,
    config: PipelineConfig,
    saved_keys: SavedApiKeys,
    env_keys: Mapping[str, SecretStr | None],
) -> dict[str, ResolvedKey]:
    """Decide the key of each supported provider and its source.

    A saved key fits only the base URL it was entered for. An environment key fits only the YAML base URL.
    A saved key wins when both fit.
    """
    resolved = {}
    for name in PROVIDER_CLASSES:
        effective_base_url = config.providers[name].base_url if name in config.providers else None
        yaml_base_url = yaml_config.providers[name].base_url if name in yaml_config.providers else None
        saved = saved_keys.providers.get(name)
        env_key = env_keys.get(name)
        if saved is not None and saved.base_url == effective_base_url:
            resolved[name] = ResolvedKey(saved.key, "saved")
        elif env_key and yaml_base_url == effective_base_url:
            resolved[name] = ResolvedKey(env_key, "environment")
        else:
            resolved[name] = ResolvedKey(None, None)
    return resolved


def resolve_saved_settings(
    yaml_config: PipelineConfig, store: SettingsStore, env_keys: Mapping[str, SecretStr | None]
) -> tuple[PipelineConfig, dict[str, SecretStr | None]]:
    """Resolve the effective config and the key of each provider from the saved files."""
    config = resolve_effective_config(yaml_config, store.load_models())
    keys = resolve_api_keys(yaml_config, config, store.load_api_keys(), env_keys)
    return config, {name: key.secret for name, key in keys.items()}
