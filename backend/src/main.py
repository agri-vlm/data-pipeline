"""Composition root: builds long-lived collaborators in the lifespan and mounts every feature router."""

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

import psycopg
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from psycopg_pool import ConnectionPool

from src.app_config import app_config, load_pipeline_config
from src.audits.router import router as audits_router
from src.audits.service import AuditService
from src.audits.store import AuditRepository
from src.calibration.calibration_runs import CalibrationRuns
from src.calibration.router import router as calibration_router
from src.datasets.router import router as datasets_router
from src.datasets.service import DatasetService
from src.datasets.store import DatasetStore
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
from src.pipeline.runtime import PipelineRuntimes
from src.prompts.resolve import resolve_active_config
from src.prompts.router import router as prompts_router
from src.prompts.service import PromptsService
from src.prompts.store import PromptStore
from src.reviews.router import database_unavailable
from src.reviews.router import router as reviews_router
from src.reviews.service import ReviewService
from src.reviews.store import ReviewRepository
from src.runs.checkpoints import Checkpoints
from src.runs.router import router as runs_router
from src.settings.router import router as settings_router
from src.settings.service import SettingsService
from src.settings.store import SettingsStore
from src.translation.router import router as translation_router
from src.validation.gate import BatchGateService
from src.validation.router import router as validation_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Read once per process so every run started from this app uses the same pipeline choices.
    config = load_pipeline_config()
    logging.basicConfig(level=config.app.log_level, format="%(asctime)s %(levelname)-8s %(name)s: %(message)s")
    app.title = config.app.title
    app.openapi_schema = None
    async with AsyncExitStack() as stack:
        columns = config.translation.columns if config.translation else CuratedColumns()
        checkpoints = Checkpoints(config.app.data_dir / "api-runs")
        calibration_runs = CalibrationRuns(config.app.data_dir / "calibration")
        dataset_store = DatasetStore(config.app.data_dir / "datasets", columns)
        datasets = DatasetService(dataset_store, checkpoints, calibration_runs)
        app.state.datasets = datasets
        bronze = BronzeStore(config.app.data_dir / "bronze")
        sources = SourceStore(config.app.data_dir)
        silver = SilverStore(config.app.data_dir / "silver")
        app.state.sources = SourceService(sources, SourceProfiler(), bronze, silver, dataset_store)
        app.state.silver = SilverService(sources, bronze, SilverTransformer(), silver, datasets)
        reviews = None
        audits = None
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
            reviews = ReviewService(config, ReviewRepository(pool), checkpoints)
            await asyncio.to_thread(reviews.start)
            images_root = config.validation.images_root if config.validation else None
            audits = AuditService(AuditRepository(pool), reviews, config.audit, images_root)
        app.state.reviews = reviews
        app.state.audits = audits
        app.state.batch_gate = BatchGateService(checkpoints, datasets, reviews, audits)
        api_keys = {"openai": app_config.openai.api_key}
        runtimes = PipelineRuntimes(
            app_config.pipeline.config_path,
            config,
            datasets,
            checkpoints,
            reviews,
            api_keys=api_keys,
        )
        # Push close() after the pool so the runs stop before the pool closes.
        stack.push_async_callback(runtimes.close)
        prompt_store = PromptStore(config.app.data_dir / "prompts")
        settings = SettingsService(config, SettingsStore(config.app.data_dir / "settings"), runtimes, prompt_store)
        prompts = PromptsService(
            config, prompt_store, settings, runtimes, checkpoints, calibration_runs, api_keys, reviews
        )
        # Discover prompts before resolving active.json so a recovered registry still resolves active hashes.
        prompts.sync()
        resolved = resolve_active_config(config, settings.load_config(), prompt_store, api_keys)
        runtimes.adopt(
            await runtimes.build(
                resolved.config,
                active_policy=resolved.active_policy,
                active_locked_run_id=resolved.active_locked_run_id,
                production_fallback_reason=resolved.production_fallback_reason,
            )
        )
        app.state.runtimes = runtimes
        app.state.settings = settings
        app.state.prompts = prompts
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
api_v1.include_router(audits_router)
api_v1.include_router(settings_router)
api_v1.include_router(prompts_router)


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
