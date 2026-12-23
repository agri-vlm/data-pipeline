"""Composition root: builds long-lived collaborators in the lifespan and mounts every feature router."""

import logging
from contextlib import asynccontextmanager

import yaml
from fastapi import APIRouter, FastAPI

from src.app_config import app_config
from src.generation.router import router as generation_router
from src.inference.factory import build_text_model
from src.inference.llm import ModelSettings
from src.runs.router import router as runs_router
from src.validation.router import router as validation_router

logging.basicConfig(
    level=app_config.log.level,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Read once per process so every run started from this app uses the same pipeline choices.
    app.state.pipeline_config = yaml.safe_load(app_config.pipeline.config_path.read_text(encoding="utf-8")) or {}
    models = app.state.pipeline_config.get("models")
    if models is None:
        models = {}
    if not isinstance(models, dict):
        raise ValueError("models must be a mapping of role to model settings")
    app.state.models = {}
    for role, settings in models.items():
        try:
            app.state.models[role] = build_text_model(ModelSettings.model_validate(settings))
        except ValueError as error:
            raise ValueError(f"models.{role}: {error}") from error
    yield


# The version covers the whole HTTP contract, so feature routers never name it. A breaking change gets a new prefix.
api_v1 = APIRouter(prefix="/api/v1")
api_v1.include_router(runs_router)
api_v1.include_router(generation_router)
api_v1.include_router(validation_router)

app = FastAPI(title=app_config.app_title, version="0.1.0", lifespan=lifespan)
app.include_router(api_v1)


@app.get("/health", tags=["system"])
def health() -> dict:
    return {"status": "ok"}
