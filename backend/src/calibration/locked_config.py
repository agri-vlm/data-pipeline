"""Writes the pipeline config that was tested, in the format that the app loads."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from src.calibration.combination_runner import JUDGE_ROLES
from src.calibration.schema import Combination
from src.inference.model_factory import RoleModelConfig

if TYPE_CHECKING:
    from src.app_config import PipelineConfig


def write_locked_config(
    config: PipelineConfig, candidate: Combination, min_pass_votes: int, policy_version: str, path: Path
) -> None:
    """Write `config` with the models and pass rule of the candidate and one `policy_version`.

    Paths are relative to the folder of `path`, so that the file names no home directory.
    """
    judges = dict(zip(JUDGE_ROLES, candidate.judges, strict=True))
    models = {"translation": candidate.translator, **judges}
    directory = path.parent.resolve()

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
            "validation": config.validation.model_copy(
                update={
                    "policy_version": policy_version,
                    "judge_roles": JUDGE_ROLES,
                    "min_pass_votes": min_pass_votes,
                    "allow_same_model_as_translation": any(
                        judge.model == candidate.translator.model for judge in candidate.judges
                    ),
                    "images_root": None
                    if config.validation.images_root is None
                    else relate(config.validation.images_root),
                }
            ),
        }
    )
    content = locked.model_dump(mode="json", exclude_none=True)
    content["translation_rules"] = {
        name: sorted(value) if isinstance(value, list) else value
        for name, value in content["translation_rules"].items()
    }
    path.write_text(yaml.safe_dump(content, allow_unicode=True, sort_keys=False), encoding="utf-8")
