"""HTTP routes for prompt versioning, separated metrics and live production activation."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from src.prompts.schema import (
    ActivateProductionInput,
    ActivatePromptsInput,
    CreatePromptInput,
    PromptDiffResponse,
    PromptKind,
    PromptsOverview,
    PromptVersionDetail,
    PromptVersionSummary,
    RunPromptLinks,
)
from src.prompts.service import (
    DuplicatePrompt,
    InvalidPromptActivation,
    PromptConflict,
    PromptNotFound,
    PromptsService,
)
from src.runs.router import require_json

router = APIRouter(prefix="/prompts", tags=["prompts"])
RunId = Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]+$", max_length=128)]


def get_prompts(request: Request) -> PromptsService:
    return request.app.state.prompts


@router.get("", response_model=PromptsOverview)
def list_prompts(service: PromptsService = Depends(get_prompts)) -> PromptsOverview:
    return service.overview()


# Static and multi-segment routes must precede /{kind}/{version} because FastAPI matches templates before parsing ints.
@router.get("/runs/{run_id}", response_model=RunPromptLinks)
def run_prompt_links(run_id: RunId, service: PromptsService = Depends(get_prompts)) -> RunPromptLinks:
    try:
        return service.run_links(run_id)
    except PromptNotFound as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.put("/active", response_model=PromptsOverview, dependencies=[Depends(require_json)])
async def activate_prompts(
    body: ActivatePromptsInput, service: PromptsService = Depends(get_prompts)
) -> PromptsOverview:
    try:
        return await service.activate_prompts(body)
    except PromptNotFound as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except PromptConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except InvalidPromptActivation as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/production/activate", response_model=PromptsOverview, dependencies=[Depends(require_json)])
async def activate_production(
    body: ActivateProductionInput, service: PromptsService = Depends(get_prompts)
) -> PromptsOverview:
    try:
        return await service.activate_production(body)
    except PromptConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except InvalidPromptActivation as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/production/deactivate", response_model=PromptsOverview, dependencies=[Depends(require_json)])
async def deactivate_production(service: PromptsService = Depends(get_prompts)) -> PromptsOverview:
    try:
        return await service.deactivate_production()
    except PromptConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except InvalidPromptActivation as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post(
    "/{kind}",
    response_model=PromptVersionSummary,
    status_code=201,
    dependencies=[Depends(require_json)],
)
async def create_prompt(
    kind: PromptKind, body: CreatePromptInput, service: PromptsService = Depends(get_prompts)
) -> PromptVersionSummary:
    try:
        return await service.create_version(kind, body)
    except (DuplicatePrompt, PromptConflict) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except InvalidPromptActivation as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/{kind}/diff", response_model=PromptDiffResponse)
def diff_prompts(
    kind: PromptKind,
    from_version: int = Query(ge=1),
    to_version: int = Query(ge=1),
    service: PromptsService = Depends(get_prompts),
) -> PromptDiffResponse:
    try:
        return service.diff(kind, from_version, to_version)
    except PromptNotFound as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.get("/{kind}/{version}", response_model=PromptVersionDetail)
def prompt_detail(
    kind: PromptKind, version: int = Path(ge=1), service: PromptsService = Depends(get_prompts)
) -> PromptVersionDetail:
    try:
        return service.version_detail(kind, version)
    except PromptNotFound as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
