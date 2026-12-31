"""Composition root: builds long-lived collaborators in the lifespan and mounts every feature router."""

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

import psycopg
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from psycopg_pool import ConnectionPool

from src.app_config import app_config, load_pipeline_config
from src.calibration.calibration_runs import CalibrationRuns
from src.calibration.router import router as calibration_router
from src.calibration.run_directory import RunDirectory
from src.datasets.router import router as datasets_router
from src.datasets.service import DatasetService
from src.datasets.store import DatasetStore
from src.inference.model_catalog import ModelCatalog
from src.inference.model_factory import build_models, build_providers
from src.ingestion.bronze_store import BronzeStore
from src.ingestion.curated_pair import CuratedColumns
from src.ingestion.profiler import SourceProfiler
from src.ingestion.router import router as ingestion_router
from src.ingestion.silver import SilverTransformer
from src.ingestion.silver_service import SilverService
from src.ingestion.silver_store import SilverStore
from src.ingestion.source_service import SourceService
from src.ingestion.store import SourceStore
from src.pipeline.router import router as pipeline_router
from src.reviews.router import database_unavailable
from src.reviews.router import router as reviews_router
from src.reviews.service import ReviewService
from src.reviews.store import ReviewRepository
from src.runs.checkpoints import Checkpoints
from src.runs.router import router as runs_router
from src.runs.service import RunService
from src.runs.store import RunStore
from src.translation.router import router as translation_router
from src.translation.service import TranslationService
from src.translation.translator import Translator
from src.validation.gate import BatchGateService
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
    candidates = config.calibration.build_roles() if config.calibration else {}
    # Candidate names may overlap with production roles. Only the providers are shared.
    roles = config.models | {f"calibration.{name}": role for name, role in candidates.items()}
    providers = build_providers(config.providers, roles, api_keys={"openai": app_config.openai.api_key})
    async with AsyncExitStack() as stack:
        for provider in providers.values():
            await stack.enter_async_context(provider)
        app.state.providers = providers
        app.state.models = build_models(config.providers, config.models, providers)
        app.state.model_catalog = ModelCatalog(config.models, providers)
        app.state.calibration_root = config.app.data_dir / "calibration"
        app.state.calibration_models = build_models(config.providers, candidates, providers) if candidates else {}
        columns = config.translation.columns if config.translation else CuratedColumns()
        checkpoints = Checkpoints(config.app.data_dir / "api-runs")
        dataset_store = DatasetStore(config.app.data_dir / "datasets", columns)
        app.state.datasets = DatasetService(dataset_store, checkpoints, CalibrationRuns(app.state.calibration_root))
        bronze = BronzeStore(config.app.data_dir / "bronze")
        sources = SourceStore(config.app.data_dir)
        silver = SilverStore(config.app.data_dir / "silver")
        app.state.sources = SourceService(sources, SourceProfiler(), bronze, silver, dataset_store)
        app.state.silver = SilverService(sources, bronze, SilverTransformer(), silver, app.state.datasets)
        policy = RunDirectory.active_policy(config, app_config.pipeline.config_path)
        app.state.active_policy_version = policy.version if policy else None
        app.state.reviews = None
        if app_config.review_database_url:
            pool = ConnectionPool(
                app_config.review_database_url.get_secret_value(),
                open=False,
                min_size=1,
                timeout=5,
                # End backoff before checkout times out so the next request can reconnect.
                reconnect_timeout=4,
                check=ConnectionPool.check_connection,
            )
            stack.callback(pool.close)
            pool.open()
            app.state.reviews = ReviewService(config, ReviewRepository(pool), checkpoints)
            await asyncio.to_thread(app.state.reviews.start)
        app.state.run_service = RunService(
            config, app.state.models, app.state.datasets, policy, checkpoints, app.state.reviews
        )
        stack.push_async_callback(app.state.run_service.close)
        app.state.batch_gate = BatchGateService(checkpoints, app.state.datasets, app.state.reviews)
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
api_v1.include_router(pipeline_router)
api_v1.include_router(datasets_router)
api_v1.include_router(ingestion_router)
api_v1.include_router(calibration_router)
api_v1.include_router(runs_router)
api_v1.include_router(translation_router)
api_v1.include_router(validation_router)
api_v1.include_router(reviews_router)

app = FastAPI(title=app_config.app_title, version="0.1.0", lifespan=lifespan)
app.add_exception_handler(psycopg.Error, database_unavailable)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["content-type"],
)
app.include_router(api_v1)


@app.get("/health", tags=["system"])
def health() -> dict:
    return {"status": "ok"}
