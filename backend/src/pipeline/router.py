"""Expose the available workflows without provider settings or credentials."""

from fastapi import APIRouter, Request

from src.pipeline.schema import Capabilities, PipelineStatus

router = APIRouter(prefix="/pipeline", tags=["pipeline"])


@router.get("/config", response_model=PipelineStatus)
def read_config(request: Request) -> PipelineStatus:
    state = request.app.state
    config = state.pipeline_config
    ready = state.translation is not None and state.validation is not None
    return PipelineStatus(
        api_version="v1",
        active_policy_version=state.active_policy_version,
        capabilities=Capabilities(
            dry_run=ready,
            calibration=all(
                (config.calibration, config.translation, config.validation, config.glossary, config.translation_rules)
            ),
            production=ready and state.active_policy_version is not None,
        ),
    )
