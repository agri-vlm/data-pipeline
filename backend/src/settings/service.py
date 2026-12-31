"""Read the effective model settings and apply saves to the running runtimes."""

import asyncio
from collections.abc import Mapping
from typing import Literal

from openai import AuthenticationError, OpenAIError
from pydantic import SecretStr

from src.app_config import PipelineConfig
from src.inference.model_catalog import ModelCatalog, list_provider_models
from src.inference.model_factory import PROVIDER_CLASSES, ProviderConfig
from src.pipeline.runtime import PipelineRuntime, PipelineRuntimes
from src.settings.resolve import (
    ResolvedKey,
    hash_model_sections,
    is_save_stale,
    resolve_api_keys,
    resolve_effective_config,
)
from src.settings.schema import (
    ModelCheckInput,
    ModelCheckResult,
    ModelsSettings,
    ModelsSettingsInput,
    ProviderSettings,
    RoleSettings,
)
from src.settings.store import SavedApiKey, SavedApiKeys, SavedModels, SavedProvider, SavedRole, SettingsStore


class InvalidSettings(Exception):
    """A request the API refuses with 422. The message names the location."""


class ModelCheckFailed(Exception):
    """A request the API refuses with 502 because the provider gave no usable answer."""


class ActiveRuns(Exception):
    """A save the API refuses with 409 while runs are active. The message lists the run IDs."""

    def __init__(self, run_ids: list[str]) -> None:
        super().__init__(", ".join(run_ids))


class PolicyLoss(Exception):
    """A save the API refuses with 409 because it would turn production off."""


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
        stale = is_save_stale(self._yaml_config, saved)
        keys = resolve_api_keys(self._yaml_config, config, self._store.load_api_keys(), self._env_keys)
        roles = []
        for name in self._role_names(config):
            role = config.models.get(name)
            roles.append(
                RoleSettings(
                    role=name,
                    model=role.model if role else None,
                    thinking=role.settings.get("thinking") if role else None,
                )
            )
        # A stale save is ignored. The report says so until the next save replaces the file.
        override: Literal["none", "active", "stale"] = "none"
        if stale:
            override = "stale"
        elif not config.has_same_models(self._yaml_config):
            override = "active"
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
            prices=config.effective_prices,
            override=override,
            active_policy_version=runtime.active_policy_version,
        )

    @staticmethod
    def _role_names(config: PipelineConfig) -> list[str]:
        """The roles the console shows and a save may configure: translation, then the judge roles."""
        return ["translation"] + list(config.validation.judge_roles if config.validation else ())

    async def save_models(self, body: ModelsSettingsInput) -> ModelsSettings:
        """Build the new runtime, ask the provider, then write both files and swap with no await between."""
        yaml_prices = self._yaml_config.effective_prices
        saved = SavedModels(
            providers={provider.name: SavedProvider(base_url=provider.base_url) for provider in body.providers},
            roles={role.role: SavedRole(model=role.model, thinking=role.thinking) for role in body.roles},
            # Store only an edited price, so an unedited candidate price follows a later YAML edit.
            prices={model: price for model, price in body.prices.items() if price != yaml_prices.get(model)},
            yaml_sha256=hash_model_sections(self._yaml_config),
        )
        async with self._lock:
            # Read inside the lock, or a concurrent save could lose a key.
            saved_keys = self._merge_keys(body)
            config = resolve_effective_config(self._yaml_config, saved)
            self._check_policy_loss(config, body.confirm_policy_loss)
            self._check_roles(config)
            keys = resolve_api_keys(self._yaml_config, config, saved_keys, self._env_keys)
            api_keys = {name: key.secret for name, key in keys.items()}
            try:
                runtime = await self._runtimes.build(config, api_keys)
            except ValueError as error:
                raise InvalidSettings(str(error)) from error
            await self._ask_provider(config, runtime, keys)
            active = self._runtimes.current.run_service.active_run_ids()
            if active:
                raise ActiveRuns(active)
            # Write the keys first. After a crash between the writes, a new key still fits the old models.
            # Only a save that also changes the base URL then needs the key again.
            self._store.save_api_keys(saved_keys)
            self._store.save_models(saved)
            self._runtimes.current = runtime
            return self.read_models()

    async def check_models(self, body: ModelCheckInput) -> ModelCheckResult:
        """Ask one provider for its model list. Saves nothing and builds no runtime."""
        name = body.provider
        if name not in PROVIDER_CLASSES:
            raise InvalidSettings(f"providers.{name}: unsupported provider")
        key = body.api_key if body.api_key is not None else self._resolve_key(name, body.base_url)
        if key is None:
            raise InvalidSettings(f"providers.{name}: no key fits this base URL. Enter a key and check again.")
        provider = PROVIDER_CLASSES[name][0](base_url=body.base_url, api_key=key.get_secret_value())
        try:
            async with provider:
                return ModelCheckResult(models=await list_provider_models(provider))
        except AuthenticationError as error:
            raise InvalidSettings(f"providers.{name}: the provider refused the key") from error
        except (OpenAIError, AttributeError, TypeError, ValueError) as error:
            # The SDK does not check a 200 answer, so a web page or another JSON shape fails with a plain error.
            # Name only the error type; the provider's own text can repeat a part of the key.
            raise ModelCheckFailed(
                f"providers.{name}: no model list ({type(error).__name__}). Check the base URL and the key."
            ) from error

    def _resolve_key(self, name: str, base_url: str | None) -> SecretStr | None:
        """Resolve the saved or environment key that fits the entered base URL, if one exists."""
        providers = dict(self._yaml_config.providers)
        providers[name] = ProviderConfig(base_url=base_url)
        config = self._yaml_config.model_copy(update={"providers": providers})
        keys = resolve_api_keys(self._yaml_config, config, self._store.load_api_keys(), self._env_keys)
        return keys[name].secret

    def _check_policy_loss(self, config: PipelineConfig, confirmed: bool) -> None:
        """Refuse a save that turns production off, unless the user confirmed the loss."""
        if (
            self._runtimes.current.active_policy is not None
            and not confirmed
            and not config.has_same_models(self._yaml_config)
        ):
            raise PolicyLoss(
                "Production turns off with this save, because the active policy belongs to the YAML models. "
                "Confirm the loss of the policy to save."
            )

    def _check_roles(self, config: PipelineConfig) -> None:
        """Refuse a configured role outside translation and the validation judge roles."""
        allowed = set(self._role_names(config))
        for name in config.models:
            if name not in allowed:
                raise InvalidSettings(f"models.{name}: unknown role")

    async def _ask_provider(
        self, config: PipelineConfig, runtime: PipelineRuntime, keys: dict[str, ResolvedKey]
    ) -> None:
        """Ask the provider for each changed model and for every model of a changed provider."""
        roles = self._changed_roles(config, keys)
        if not roles:
            return
        catalog = ModelCatalog({name: config.models[name] for name in roles}, runtime.providers)
        for status in await catalog.check_models():
            if status.status == "available":
                continue
            role = status.roles[0]
            provider = config.models[role].model.partition(":")[0]
            if status.status == "not_found":
                raise InvalidSettings(f"models.{role}: the provider does not know the model {status.model}")
            if status.error == "AuthenticationError":
                raise InvalidSettings(f"providers.{provider}: the provider refused the key")
            # Name only the error type. The provider's own text can repeat a part of the key.
            raise ModelCheckFailed(
                f"providers.{provider}: could not check the model {status.model} ({status.error}). "
                "Check the base URL and the key, then save again."
            )

    def _changed_roles(self, config: PipelineConfig, keys: dict[str, ResolvedKey]) -> list[str]:
        """Roles whose model changed, plus every role of a provider whose base URL or key changed."""
        current = self._runtimes.current
        current_keys = resolve_api_keys(self._yaml_config, current.config, self._store.load_api_keys(), self._env_keys)
        changed_providers = {
            name
            for name in PROVIDER_CLASSES
            if config.providers.get(name) != current.config.providers.get(name)
            or keys[name].secret != current_keys[name].secret
        }
        return [
            name
            for name, role in config.models.items()
            if current.config.models.get(name) != role or role.model.partition(":")[0] in changed_providers
        ]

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
