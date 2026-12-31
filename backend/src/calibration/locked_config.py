"""Writes the pipeline config that was tested, in the format that the app loads."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from src.calibration.calibration_plan import CalibrationPlan
from src.calibration.schema import JUDGE_ROLES
from src.inference.model_factory import RoleModelConfig
from src.runs.policy import describe_rules

if TYPE_CHECKING:
    from src.app_config import PipelineConfig


def update_locked_config(
    config: PipelineConfig, plan: CalibrationPlan | None, policy_version: str, path: Path
) -> Path | None:
    """Save the tested config on success and remove the lock after a failed final test."""
    if plan is None:
        path.unlink(missing_ok=True)
        return None
    candidate = plan.combination
    validation = candidate.build_validation_settings(config.validation, plan.min_pass_votes)
    judges = dict(zip(JUDGE_ROLES, candidate.judges, strict=True))
    models = {"translation": candidate.translator, **judges}
    directory = path.parent.resolve()

    # Use relative paths so the locked config contains no home directory.
    def relate(target: Path) -> Path:
        return Path(os.path.relpath(target.resolve(), directory))

    locked = config.model_copy(
        update={
            "models": {
                role: RoleModelConfig(model=model.model, settings=model.settings) for role, model in models.items()
            },
            "glossary": config.glossary.model_copy(update={"path": relate(config.glossary.path)}),
            "translation": config.translation.model_copy(
                update={"policy_version": policy_version, "source": relate(config.translation.source)}
            ),
            "validation": validation.model_copy(
                update={
                    "policy_version": policy_version,
                    "images_root": None if validation.images_root is None else relate(validation.images_root),
                }
            ),
        }
    )
    # The final test does not test the prices, so the locked file does not carry them.
    content = locked.model_dump(mode="json", exclude_none=True, exclude={"app", "prices"})
    # Only carry settings from the source YAML. Local environment values stay on this machine.
    app = config.app.model_dump(mode="json", exclude_unset=True)
    if "data_dir" in app:
        app["data_dir"] = str(relate(config.app.data_dir))
    if app:
        content["app"] = app
    content["translation_rules"] = describe_rules(config.translation_rules)
    path.write_text(yaml.safe_dump(content, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path
