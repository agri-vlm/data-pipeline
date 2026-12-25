"""Composition root: builds long-lived collaborators in the lifespan and mounts every feature router."""

import hashlib
import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import APIRouter, FastAPI

from src.app_config import app_config, load_pipeline_config
from src.inference.model_factory import build_models, build_providers
from src.runs.router import router as runs_router
from src.translation.router import router as translation_router
from src.translation.schema import TranslationRequest
from src.translation.service import TranslationService
from src.validation.router import router as validation_router
from src.validation.service import (
    ValidationService,
    build_default_judge_runner,
    build_default_rule_checker,
)

logging.basicConfig(
    level=app_config.log.level,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Read once per process so every run started from this app uses the same pipeline choices.
    app.state.pipeline_config = config = load_pipeline_config(app_config.pipeline.config_path)
    providers = build_providers(config.providers, config.models, api_keys={"openai": app_config.openai.api_key})
    async with AsyncExitStack() as stack:
        for provider in providers.values():
            await stack.enter_async_context(provider)
        app.state.providers = providers
        app.state.models = build_models(config.providers, config.models, providers)
        app.state.translation = None
        model = app.state.models.get("translation")
        if model is not None and config.translation and config.glossary:
            app.state.translation = TranslationService(
                model, config.translation, config.glossary, app_config.pipeline.data_dir / "runs"
            )
        app.state.validation = None
        validation = config.validation
        if validation is not None and config.translation_rules and config.glossary:
            judge_models = {role: app.state.models[role] for role in validation.judge_roles if role in app.state.models}
            if len(judge_models) == len(validation.judge_roles):
                if not validation.allow_same_model_as_translation and model is not None:
                    translation_key = (model.system, model.model_name)
                    for role, judge_model in judge_models.items():
                        if (judge_model.system, judge_model.model_name) == translation_key:
                            raise ValueError(f"Judge role '{role}' cannot use the same model as translation")
                judge_metadata = {
                    role: {
                        "model": judge_model.model_name,
                        "provider": judge_model.system,
                        "settings_sha256": hashlib.sha256(
                            json.dumps(judge_model.settings, sort_keys=True).encode()
                        ).hexdigest(),
                    }
                    for role, judge_model in judge_models.items()
                }
                repair_pair = None
                if app.state.translation is not None:
                    translation_service = app.state.translation

                    async def repair_pair(run_id: str, batch_id: str, pair_id: str, repair_feedback: str):
                        request = TranslationRequest(
                            run_id=run_id,
                            batch_id=batch_id,
                            pair_ids=[pair_id],
                            repair_feedback=repair_feedback,
                        )
                        return (await translation_service.translate(request))[0]

                app.state.validation = ValidationService(
                    settings=validation,
                    rule_settings=config.translation_rules,
                    glossary=config.glossary,
                    runs=app_config.pipeline.data_dir / "runs",
                    rule_checker=build_default_rule_checker(config.translation_rules),
                    judge_runner=build_default_judge_runner(judge_models, validation.judge_prompt),
                    judge_models_metadata=judge_metadata,
                    repair_pair=repair_pair,
                )
        yield


# The version covers the whole HTTP contract, so feature routers never name it. A breaking change gets a new prefix.
api_v1 = APIRouter(prefix="/api/v1")
api_v1.include_router(runs_router)
api_v1.include_router(translation_router)
api_v1.include_router(validation_router)

app = FastAPI(title=app_config.app_title, version="0.1.0", lifespan=lifespan)
app.include_router(api_v1)


@app.get("/health", tags=["system"])
def health() -> dict:
    return {"status": "ok"}
