"""Resolve the effective runtime config from the YAML, saved model choices and prompt state."""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import SecretStr

from src.app_config import PipelineConfig, load_pipeline_config
from src.calibration.run_directory import RunDirectory
from src.inference.model_factory import PROVIDER_CLASSES
from src.prompts.store import PromptRegistry, PromptStore, SavedPromptState
from src.runs.policy import ActivePolicy

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolvedConfig:
    """The effective config and console production status for one runtime build."""

    config: PipelineConfig
    active_policy: ActivePolicy | None = None
    active_locked_run_id: str | None = None
    production_fallback_reason: str | None = None
    production_fallback_kind: Literal["ineligible", "missing_key"] | None = None


def resolve_active_config(
    yaml_config: PipelineConfig,
    base_config: PipelineConfig,
    prompt_store: PromptStore,
    api_keys: Mapping[str, SecretStr | None],
    *,
    state_override: SavedPromptState | None = None,
    registry_override: PromptRegistry | None = None,
) -> ResolvedConfig:
    """Overlay a console-activated locked policy or the saved prompt overrides onto `base_config`.

    A console-activated locked policy wins over `model-choices.json` and the YAML prompts.
    If verification fails or an environment API key is missing, resolution falls back to
    `base_config` with `production_fallback_reason` so startup never crashes.
    """
    state = prompt_store.load_active() if state_override is None else state_override
    fallback_reason: str | None = None
    fallback_kind: Literal["ineligible", "missing_key"] | None = None
    if state.active_locked_run_id is not None:
        run_id = state.active_locked_run_id
        locked_path = yaml_config.app.data_dir / "calibration" / run_id / "locked.yaml"
        locked_config = _load_locked_config(locked_path)
        if locked_config is None:
            fallback_reason = f"The locked config of calibration run {run_id} is missing or unreadable"
            fallback_kind = "ineligible"
        else:
            policy, reason = RunDirectory.verify_active_policy(
                locked_config, locked_path, data_dir=yaml_config.app.data_dir
            )
            if policy is None:
                fallback_reason = f"Calibration run {run_id} is not eligible: {reason}"
                fallback_kind = "ineligible"
            else:
                overlaid = _overlay_locked(yaml_config, locked_config)
                missing = _missing_key_reason(overlaid, api_keys)
                if missing is not None:
                    fallback_reason = f"Calibration run {run_id}: {missing}"
                    fallback_kind = "missing_key"
                else:
                    return ResolvedConfig(overlaid, policy, run_id, None, None)

    registry = prompt_store.load_registry() if registry_override is None else registry_override
    config = _apply_prompt_hashes(base_config, state, registry)
    return ResolvedConfig(config, None, None, fallback_reason, fallback_kind)


def apply_prompt_overrides(config: PipelineConfig, prompt_store: PromptStore) -> PipelineConfig:
    """Apply saved prompt overrides onto a config (used when saving Settings model choices)."""
    state = prompt_store.load_active()
    if state.translation_sha256 is None and state.validation_sha256 is None:
        return config
    return _apply_prompt_hashes(config, state, prompt_store.load_registry())


def _load_locked_config(locked_path: Path) -> PipelineConfig | None:
    if not locked_path.is_file():
        return None
    try:
        return load_pipeline_config(locked_path)
    except (OSError, ValueError, yaml.YAMLError):
        return None


def _overlay_locked(yaml_config: PipelineConfig, locked_config: PipelineConfig) -> PipelineConfig:
    """Overlay a verified locked policy onto the startup YAML, keeping local app, calibration and prices."""
    validation = locked_config.validation
    if (
        validation is not None
        and yaml_config.validation is not None
        and validation.images_root is not None
        and yaml_config.validation.images_root is not None
        and validation.images_root.resolve() == yaml_config.validation.images_root.resolve()
    ):
        # Keep the YAML path string when both resolve to the same folder so calibration pins stay stable.
        validation = validation.model_copy(update={"images_root": yaml_config.validation.images_root})
    return yaml_config.model_copy(
        update={
            "providers": locked_config.providers,
            "models": locked_config.models,
            "prices": locked_config.effective_prices | yaml_config.prices,
            "translation": locked_config.translation,
            "validation": validation,
            "translation_rules": locked_config.translation_rules or yaml_config.translation_rules,
            "glossary": locked_config.glossary,
        }
    )


def _apply_prompt_hashes(config: PipelineConfig, state: SavedPromptState, registry: PromptRegistry) -> PipelineConfig:
    """Replace prompts in `config` with the saved active versions that exist in the registry."""
    updates = {}
    if state.translation_sha256 is not None and config.translation is not None:
        version = registry.find("translation", state.translation_sha256)
        if version is not None:
            updates["translation"] = config.translation.model_copy(update={"prompt": version.content})
        else:
            logger.warning(
                "Skip the saved translation prompt (%s): it is not in prompts/registry.json.",
                state.translation_sha256[:12],
            )
    if state.validation_sha256 is not None and config.validation is not None:
        version = registry.find("validation", state.validation_sha256)
        if version is not None:
            updates["validation"] = config.validation.model_copy(update={"judge_prompt": version.content})
        else:
            logger.warning(
                "Skip the saved validation prompt (%s): it is not in prompts/registry.json.",
                state.validation_sha256[:12],
            )
    return config.model_copy(update=updates) if updates else config


def _missing_key_reason(config: PipelineConfig, api_keys: Mapping[str, SecretStr | None]) -> str | None:
    """Name the first used provider that lacks an environment API key."""
    roles = dict(config.models)
    if config.calibration is not None:
        roles.update(config.calibration.build_roles())
    for name in sorted({role.model.partition(":")[0] for role in roles.values()}):
        if name in config.providers and name in PROVIDER_CLASSES and not api_keys.get(name):
            return f"providers.{name}: missing API key in environment"
    return None
