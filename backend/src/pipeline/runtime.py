"""Build and hold the parts of the app that depend on the configured models."""

import asyncio
from collections.abc import Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from pydantic_ai.models import Model
from pydantic_ai.providers import Provider

from src.app_config import PipelineConfig
from src.calibration.run_directory import RunDirectory
from src.datasets.service import DatasetService
from src.inference.model_catalog import ModelCatalog
from src.inference.model_factory import build_models, build_providers
from src.reviews.service import ReviewService
from src.runs.checkpoints import Checkpoints
from src.runs.policy import ActivePolicy
from src.runs.service import RunService
from src.runs.store import RunStore
from src.translation.service import TranslationService
from src.translation.translator import Translator
from src.validation.service import ValidationService


@dataclass(frozen=True)
class PipelineRuntime:
    """Everything that depends on the configured models."""

    config: PipelineConfig
    providers: dict[str, Provider[Any]]
    models: dict[str, Model]
    model_catalog: ModelCatalog
    calibration_models: dict[str, Model]
    active_policy: ActivePolicy | None
    run_service: RunService
    translation: TranslationService | None
    validation: ValidationService | None
    active_locked_run_id: str | None = None
    production_fallback_reason: str | None = None
    _stack: AsyncExitStack | None = None

    @property
    def active_policy_version(self) -> str | None:
        return self.active_policy.version if self.active_policy else None

    async def close(self) -> None:
        """Close this runtime's own clients and run service."""
        if self._stack is not None:
            await self._stack.aclose()


class PipelineRuntimes:
    """Build runtimes and keep their clients and run services open until close()."""

    current: PipelineRuntime

    def __init__(
        self,
        config_path: Path,
        yaml_config: PipelineConfig,
        datasets: DatasetService,
        checkpoints: Checkpoints,
        reviews: ReviewService | None,
        api_keys: Mapping[str, SecretStr | None],
    ) -> None:
        self._yaml_config = yaml_config
        # Read the locked file only at startup. A later edit of the file must not turn production on or off.
        self._yaml_policy = RunDirectory.active_policy(yaml_config, config_path, data_dir=yaml_config.app.data_dir)
        self._datasets = datasets
        self._checkpoints = checkpoints
        self._reviews = reviews
        self._api_keys = api_keys
        self._stack = AsyncExitStack()
        self.lock = asyncio.Lock()

    async def build(
        self,
        config: PipelineConfig,
        *,
        active_policy: ActivePolicy | None = None,
        active_locked_run_id: str | None = None,
        production_fallback_reason: str | None = None,
    ) -> PipelineRuntime:
        """Build one runtime. Its clients and run service stay open until close() or adoption."""
        stack = AsyncExitStack()
        try:
            candidates = config.calibration.build_roles() if config.calibration else {}
            # Candidate names may overlap with production roles. Only the providers are shared.
            roles = config.models | {f"calibration.{name}": role for name, role in candidates.items()}
            providers = self._reuse_providers(config)
            if providers is None:
                providers = build_providers(config.providers, roles, api_keys=self._api_keys)
                for provider in providers.values():
                    await stack.enter_async_context(provider)
            models = build_models(config.providers, config.models, providers)
            # Console production supplies its verified policy; startup YAML applies when models and prompts match.
            policy = (
                active_policy
                if active_policy is not None
                else (self._yaml_policy if self._matches_yaml_policy(config) else None)
            )
            run_service = RunService(config, models, self._datasets, policy, self._checkpoints, self._reviews)
            stack.push_async_callback(run_service.close)
            translation = None
            validation = None
            if config.glossary:
                runs = RunStore(config.app.data_dir / "runs", config.glossary)
                model = models.get("translation")
                if model is not None and config.translation:
                    translation = TranslationService(Translator(model, config.translation), runs)
                if config.validation and config.translation_rules:
                    validation = ValidationService.build(
                        config.validation, config.translation_rules, models, runs, translation
                    )
            return PipelineRuntime(
                config=config,
                providers=providers,
                models=models,
                model_catalog=ModelCatalog(config.models, providers),
                calibration_models=build_models(config.providers, candidates, providers) if candidates else {},
                active_policy=policy,
                run_service=run_service,
                translation=translation,
                validation=validation,
                active_locked_run_id=active_locked_run_id,
                production_fallback_reason=production_fallback_reason,
                _stack=stack,
            )
        except BaseException:
            await stack.aclose()
            raise

    def adopt(self, runtime: PipelineRuntime) -> None:
        """Swap in a new current runtime. Previous runtimes stay open until shutdown."""
        self._stack.push_async_callback(runtime.close)
        self.current = runtime

    def _reuse_providers(self, config: PipelineConfig) -> dict[str, Provider[Any]] | None:
        current = getattr(self, "current", None)
        if current is None:
            return None
        if (
            config.providers == current.config.providers
            and config.models == current.config.models
            and config.calibration == current.config.calibration
        ):
            return current.providers
        return None

    def _matches_yaml_policy(self, config: PipelineConfig) -> bool:
        if config.models != self._yaml_config.models:
            return False
        yaml_translation = self._yaml_config.translation.prompt if self._yaml_config.translation else None
        config_translation = config.translation.prompt if config.translation else None
        yaml_validation = self._yaml_config.validation.judge_prompt if self._yaml_config.validation else None
        config_validation = config.validation.judge_prompt if config.validation else None
        return config_translation == yaml_translation and config_validation == yaml_validation

    async def close(self) -> None:
        """Close each run service before its provider clients."""
        await self._stack.aclose()
