"""Start, inspect and control API runs."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from src.runs.schema import Identifier, RunRequest, RunSummary
from src.runs.service import RunService
from src.runs.store import RunConflict
from src.validation.gate import BatchGateService
from src.validation.schema import BatchGateReport, PairVerdict

router = APIRouter(prefix="/runs", tags=["runs"])


def require_json(request: Request) -> None:
    """Allow a cross-origin POST only with a JSON body, which an HTML form cannot send."""
    if request.method == "POST" and "origin" in request.headers:
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "Use application/json to control a run.")


async def get_service(request: Request) -> RunService:
    require_json(request)
    return request.app.state.run_service


Service = Annotated[RunService, Depends(get_service)]


def get_batch_gate(request: Request) -> BatchGateService:
    require_json(request)
    return request.app.state.batch_gate


BatchGate = Annotated[BatchGateService, Depends(get_batch_gate)]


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


@router.post("/{run_id}/gate", response_model=BatchGateReport)
def run_gate(run_id: Identifier, gate: BatchGate) -> BatchGateReport:
    try:
        return gate.run_gate(run_id)
    except KeyError as error:
        raise HTTPException(404, "Unknown run") from error
    except RunConflict as error:
        raise HTTPException(409, str(error)) from error


@router.get("/{run_id}/gates", response_model=list[BatchGateReport])
def list_gate_reports(run_id: Identifier, service: Service) -> list[BatchGateReport]:
    summary = service.checkpoints.get_summary(run_id)
    if summary is None:
        raise HTTPException(404, "Unknown run")
    return service.checkpoints.read_gate_reports(summary)
