"""Read the effective model settings and apply saves to the running runtimes."""

import asyncio
from collections.abc import Mapping

from pydantic import SecretStr

from src.app_config import PipelineConfig
from src.inference.model_factory import PROVIDER_CLASSES
from src.pipeline.runtime import PipelineRuntimes
from src.runs.policy import hash_json
from src.settings.resolve import resolve_api_keys, resolve_effective_config
from src.settings.schema import ModelsSettings, ModelsSettingsInput, ProviderSettings, RoleSettings
from src.settings.store import SavedApiKey, SavedApiKeys, SavedModels, SavedProvider, SavedRole, SettingsStore


class SettingsService:
    """Read the effective settings and apply saves to the running runtimes."""

    def __init__(
        self,
        yaml_config: PipelineConfig,
        store: SettingsStore,
        runtimes: PipelineRuntimes,
        env_keys: Mapping[str, SecretStr | None],
    ) -> None:
        self._yaml_config = yaml_config
        self._store = store
        self._runtimes = runtimes
        self._env_keys = env_keys
        self._lock = asyncio.Lock()

    def read_models(self) -> ModelsSettings:
        """Assemble the effective settings that the console shows."""
        runtime = self._runtimes.current
        config = runtime.config
        saved = self._store.load_models()
        keys = resolve_api_keys(self._yaml_config, config, self._store.load_api_keys(), self._env_keys)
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
                    key_source=keys[name].source,
                )
                for name in PROVIDER_CLASSES
            ],
            roles=roles,
            prices=dict(saved.prices) if saved else {},
            override="active" if changed else "none",
            active_policy_version=runtime.active_policy_version,
        )

    async def save_models(self, body: ModelsSettingsInput) -> ModelsSettings:
        """Build the new runtime, then write both files and swap it in with no await between."""
        saved = SavedModels(
            providers={provider.name: SavedProvider(base_url=provider.base_url) for provider in body.providers},
            roles={role.role: SavedRole(model=role.model, thinking=role.thinking) for role in body.roles},
            prices=body.prices,
            yaml_sha256=hash_json(self._yaml_config.model_dump(mode="json", include={"providers", "models"})),
        )
        async with self._lock:
            # Read inside the lock, or a concurrent save could lose a key.
            saved_keys = self._merge_keys(body)
            config = resolve_effective_config(self._yaml_config, saved)
            keys = resolve_api_keys(self._yaml_config, config, saved_keys, self._env_keys)
            api_keys = {name: key.secret for name, key in keys.items()}
            runtime = await self._runtimes.build(config, api_keys)
            # Write the keys first. A crash between the writes leaves the new key unused,
            # so the next startup keeps the old consistent state.
            self._store.save_api_keys(saved_keys)
            self._store.save_models(saved)
            self._runtimes.current = runtime
            return self.read_models()

    def _merge_keys(self, body: ModelsSettingsInput) -> SavedApiKeys:
        """Keep each saved key unless the request enters a new one for its provider."""
        existing = self._store.load_api_keys().providers
        providers = {}
        for provider in body.providers:
            if provider.api_key is not None:
                providers[provider.name] = SavedApiKey(key=provider.api_key, base_url=provider.base_url)
            elif provider.name in existing:
                providers[provider.name] = existing[provider.name]
        return SavedApiKeys(providers=providers)
