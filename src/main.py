"""Composition root: builds long-lived collaborators in the lifespan and mounts every feature router."""

import logging
from contextlib import asynccontextmanager

import yaml
from fastapi import FastAPI

from src.app_config import app_config
from src.generation.router import router as generation_router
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
    yield


app = FastAPI(title=app_config.app_title, version="0.1.0", lifespan=lifespan)
app.include_router(runs_router)
app.include_router(generation_router)
app.include_router(validation_router)


@app.get("/health", tags=["system"])
def health() -> dict:
    return {"status": "ok"}
