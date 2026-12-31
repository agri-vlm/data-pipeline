"""Resolve the effective model settings and apply saves to the running runtimes."""

import asyncio
from collections.abc import Mapping

from pydantic import SecretStr

from src.app_config import PipelineConfig
from src.inference.model_factory import PROVIDER_CLASSES, ProviderConfig, RoleModelConfig
from src.pipeline.runtime import PipelineRuntimes
from src.runs.policy import hash_json
from src.settings.schema import ModelsSettings, ModelsSettingsInput, ProviderSettings, RoleSettings
from src.settings.store import SavedModels, SavedProvider, SavedRole, SettingsStore


def resolve_effective_config(yaml_config: PipelineConfig, saved: SavedModels | None) -> PipelineConfig:
    """Apply the saved providers and roles over the YAML config."""
    if saved is None:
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
    return yaml_config.model_copy(update={"providers": providers, "models": models})


class SettingsService:
    """Read the effective settings and apply saves to the running runtimes."""

    def __init__(
        self,
        yaml_config: PipelineConfig,
        store: SettingsStore,
        runtimes: PipelineRuntimes,
        api_keys: Mapping[str, SecretStr | None],
    ) -> None:
        self._yaml_config = yaml_config
        self._store = store
        self._runtimes = runtimes
        self._api_keys = api_keys
        self._lock = asyncio.Lock()

    def read_models(self) -> ModelsSettings:
        """Assemble the effective settings that the console shows."""
        runtime = self._runtimes.current
        config = runtime.config
        saved = self._store.load_models()
        role_names = ["translation"] + list(config.validation.judge_roles if config.validation else [])
        roles = []
        for name in role_names:
            role = config.models.get(name)
            roles.append(
                RoleSettings(
                    role=name,
                    model=role.model if role else None,
                    thinking=role.settings.get("thinking") if role else None,
                )
            )
        changed = config.providers != self._yaml_config.providers or config.models != self._yaml_config.models
        return ModelsSettings(
            providers=[
                ProviderSettings(
                    name=name,
                    base_url=config.providers[name].base_url if name in config.providers else None,
                    key_source="environment" if self._api_keys.get(name) is not None else None,
                )
                for name in PROVIDER_CLASSES
            ],
            roles=roles,
            prices=dict(saved.prices) if saved else {},
            override="active" if changed else "none",
            active_policy_version=runtime.active_policy_version,
        )

    async def save_models(self, body: ModelsSettingsInput) -> ModelsSettings:
        """Build the new runtime, then write the file and swap it in with no await between."""
        saved = SavedModels(
            providers={provider.name: SavedProvider(base_url=provider.base_url) for provider in body.providers},
            roles={role.role: SavedRole(model=role.model, thinking=role.thinking) for role in body.roles},
            prices=body.prices,
            yaml_sha256=hash_json(self._yaml_config.model_dump(mode="json", include={"providers", "models"})),
        )
        async with self._lock:
            config = resolve_effective_config(self._yaml_config, saved)
            runtime = await self._runtimes.build(config, self._api_keys)
            self._store.save_models(saved)
            self._runtimes.current = runtime
            return self.read_models()
