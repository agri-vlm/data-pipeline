"""Register and publish local raw sources separately from curated datasets."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID
from zipfile import BadZipFile

import duckdb
from fastapi import APIRouter, Depends, HTTPException, Request

from src.datasets.schema import DatasetSummary
from src.ingestion.schema import (
    CurationRequest,
    DeletedSource,
    Identifier,
    Profile,
    ProfileRequest,
    RunRequest,
    SilverRequest,
    SilverResult,
    Source,
    SourceSettings,
    Upload,
)
from src.ingestion.silver_service import SilverService
from src.ingestion.source_service import SourceService
from src.ingestion.store import SourceConflict


async def translate_errors() -> AsyncIterator[None]:
    try:
        yield
    except FileNotFoundError as error:
        raise HTTPException(404, str(error)) from error
    except SourceConflict as error:
        raise HTTPException(409, str(error)) from error
    except (ValueError, BadZipFile) as error:
        raise HTTPException(422, str(error)) from error
    except duckdb.Error as error:
        raise HTTPException(422, "Cannot read the source table. Check the table format.") from error


def get_service(request: Request) -> SourceService:
    return request.app.state.sources


def get_silver(request: Request) -> SilverService:
    return request.app.state.silver


router = APIRouter(prefix="/ingestion", tags=["ingestion"], dependencies=[Depends(translate_errors)])
Service = Annotated[SourceService, Depends(get_service)]
Silver = Annotated[SilverService, Depends(get_silver)]


@router.post(
    "/uploads",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
async def upload_file(request: Request, filename: str, service: Service) -> Upload:
    if request.headers.get("content-type", "").split(";")[0].lower() != "application/octet-stream":
        raise HTTPException(415, "Expected application/octet-stream")
    return await service.store.upload(filename, request.stream())


@router.post("/sources/profile")
def profile_source(body: ProfileRequest, service: Service) -> Profile:
    return service.profile(body.upload_ids)


@router.put("/sources/{name}/{revision}")
def register_source(name: Identifier, revision: Identifier, body: SourceSettings, service: Service) -> Source:
    return service.register(name, revision, body)


@router.delete("/sources/{name}/{revision}", response_model=DeletedSource)
def delete_source(name: Identifier, revision: Identifier, service: Service) -> DeletedSource:
    return service.delete(name, revision)


@router.get("/sources")
def list_sources(service: Service) -> list[Source]:
    return service.list_sources()


@router.get("/sources/{name}/{revision}")
def get_source(name: Identifier, revision: Identifier, service: Service) -> Source:
    return service.get(name, revision)


@router.post("/runs")
def ingest_source(body: RunRequest, service: Service) -> Source:
    return service.run(body.name, body.revision)


@router.get("/runs/{run_id}")
def get_run(run_id: UUID, service: Service) -> Source:
    return service.get_run(run_id)


@router.get("/sources/{name}/{revision}/manifest")
def get_manifest(name: Identifier, revision: Identifier, service: Service) -> dict:
    return service.get_manifest(name, revision)


@router.post("/sources/{name}/{revision}/verification")
def verify_images(name: Identifier, revision: Identifier, service: Service) -> Source:
    return service.verify(name, revision)


@router.get("/sources/{name}/{revision}/profile")
def explore_source(name: Identifier, revision: Identifier, service: Service) -> Profile:
    return service.explore(name, revision)


@router.post("/sources/{name}/{revision}/silver")
def transform_source(silver: Silver, name: Identifier, revision: Identifier, body: SilverRequest) -> SilverResult:
    return silver.transform(name, revision, body)


@router.get("/sources/{name}/{revision}/silver")
def list_results(silver: Silver, name: Identifier, revision: Identifier) -> list[SilverResult]:
    return silver.list_results(name, revision)


@router.post("/sources/{name}/{revision}/curate")
def publish_curated(silver: Silver, name: Identifier, revision: Identifier, body: CurationRequest) -> DatasetSummary:
    return silver.curate(name, revision, body)
