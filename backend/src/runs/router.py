"""Start, inspect and control API runs."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from src.runs.schema import Identifier, RunRequest, RunSummary
from src.runs.service import RunService
from src.runs.store import RunConflict
from src.validation.schema import PairVerdict

router = APIRouter(prefix="/runs", tags=["runs"])


async def get_service(request: Request) -> RunService:
    if request.method == "POST" and "origin" in request.headers:
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "Use application/json to control a run.")
    return request.app.state.run_service


Service = Annotated[RunService, Depends(get_service)]


@router.post("", response_model=RunSummary)
async def create_run(body: RunRequest, service: Service):
    try:
        return await service.start(body.run_id, body)
    except RunConflict as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("", response_model=list[RunSummary])
def list_runs(service: Service):
    summaries = service.checkpoints.list_runs()
    service.apply_counts(summaries)
    return summaries


@router.get("/{run_id}", response_model=RunSummary)
def get_run(run_id: Identifier, service: Service):
    summary = service.checkpoints.get_summary(run_id)
    if summary is None:
        raise HTTPException(404, "Unknown run")
    service.apply_counts([summary])
    return summary


@router.get("/{run_id}/pairs", response_model=list[PairVerdict])
def list_pairs(run_id: Identifier, service: Service):
    summary = service.checkpoints.get_summary(run_id)
    if not summary:
        raise HTTPException(404, "Unknown run")
    pairs = service.checkpoints.read_pairs(summary)
    if service.reviews and summary.counts_by_status.get("pending"):
        return service.reviews.apply_decisions(summary, pairs)
    return pairs


@router.post("/{run_id}/resume", response_model=RunSummary)
async def resume_run(run_id: Identifier, service: Service):
    try:
        return await service.start(run_id)
    except KeyError as error:
        raise HTTPException(404, "Unknown run") from error
    except (RunConflict, ValueError) as error:
        raise HTTPException(409, str(error)) from error


@router.post("/{run_id}/cancel", response_model=RunSummary)
async def cancel_run(run_id: Identifier, service: Service):
    try:
        return await service.cancel(run_id)
    except KeyError as error:
        raise HTTPException(404, "Unknown run") from error
    except RunConflict as error:
        raise HTTPException(409, str(error)) from error
