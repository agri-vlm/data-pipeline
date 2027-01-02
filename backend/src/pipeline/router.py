"""Expose the available workflows without provider settings or credentials."""

from fastapi import APIRouter, Request

from src.inference.model_catalog import ModelStatus
from src.pipeline.schema import Capabilities, PipelineStatus

router = APIRouter(prefix="/pipeline", tags=["pipeline"])


@router.get("/config", response_model=PipelineStatus)
def read_config(request: Request) -> PipelineStatus:
    runtime = request.app.state.runtimes.current
    config = runtime.config
    ready = runtime.translation is not None and runtime.validation is not None
    dry_run_reason = None
    if not ready:
        missing = [
            name
            for name, section in (
                ("glossary", config.glossary),
                ("translation", config.translation),
                ("validation", config.validation),
                ("translation_rules", config.translation_rules),
            )
            if section is None
        ]
        if config.translation is not None and "translation" not in runtime.models:
            missing.append("models.translation")
        dry_run_reason = f"The config needs: {', '.join(missing)}." if missing else None
    roles = ["translation"]
    if config.validation:
        roles.extend(config.validation.judge_roles)
    participating = [runtime.models[role] for role in roles if role in runtime.models]
    batch_delivery = (
        ready and bool(participating) and all(model.batch_max_requests is not None for model in participating)
    )
    return PipelineStatus(
        api_version="v1",
        active_policy_version=runtime.active_policy_version,
        capabilities=Capabilities(
            dry_run=ready,
            calibration=all(
                (config.calibration, config.translation, config.validation, config.glossary, config.translation_rules)
            ),
            production=ready and runtime.active_policy_version is not None,
            batch_delivery=batch_delivery,
            dry_run_reason=dry_run_reason,
        ),
    )


@router.get("/models", response_model=list[ModelStatus])
async def check_models(request: Request):
    return await request.app.state.runtimes.current.model_catalog.check_models()
