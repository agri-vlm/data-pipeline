"""Composition root: builds long-lived collaborators in the lifespan and mounts every feature router."""

import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from src.app_config import app_config, load_pipeline_config
from src.generation.router import router as generation_router
from src.inference.factory import build_text_model
from src.runs.router import router as runs_router
from src.validation.router import router as validation_router

logging.basicConfig(
    level=app_config.log.level,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Read once per process so every run started from this app uses the same pipeline choices.
    app.state.pipeline_config = load_pipeline_config(app_config.pipeline.config_path)
    api_keys = {"openai": app_config.openai.api_key}
    app.state.models = {}
    for role, settings in app.state.pipeline_config.models.items():
        try:
            app.state.models[role] = build_text_model(settings, api_keys)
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
