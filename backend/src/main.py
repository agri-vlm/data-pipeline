"""Composition root: builds long-lived collaborators in the lifespan and mounts every feature router."""

import logging
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import APIRouter, FastAPI

from src.app_config import app_config, load_pipeline_config
from src.inference.model_factory import build_models, build_providers
from src.runs.router import router as runs_router
from src.runs.store import RunStore
from src.translation.router import router as translation_router
from src.translation.service import TranslationService
from src.translation.translator import Translator
from src.validation.router import router as validation_router
from src.validation.service import ValidationService


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Read once per process so every run started from this app uses the same pipeline choices.
    config = load_pipeline_config()
    app.state.pipeline_config = config
    logging.basicConfig(level=config.app.log_level, format="%(asctime)s %(levelname)-8s %(name)s: %(message)s")
    app.title = config.app.title
    app.openapi_schema = None
    providers = build_providers(config.providers, config.models, api_keys={"openai": app_config.openai.api_key})
    async with AsyncExitStack() as stack:
        for provider in providers.values():
            await stack.enter_async_context(provider)
        app.state.providers = providers
        app.state.models = build_models(config.providers, config.models, providers)
        app.state.translation = None
        app.state.validation = None
        if config.glossary:
            runs = RunStore(config.app.data_dir / "runs", config.glossary)
            model = app.state.models.get("translation")
            if model is not None and config.translation:
                app.state.translation = TranslationService(Translator(model, config.translation), runs)
            if config.validation and config.translation_rules:
                app.state.validation = ValidationService.build(
                    config.validation, config.translation_rules, app.state.models, runs, app.state.translation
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
