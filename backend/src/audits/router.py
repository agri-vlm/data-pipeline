"""Expose the blind audit to graders through the local console."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse

from src.audits.schema import AuditAssignment, AuditGrade, AuditProgress, GraderName, OpenAudit
from src.audits.service import AuditService
from src.runs.store import RunConflict

router = APIRouter(prefix="/audits", tags=["audits"])


def get_service(request: Request) -> AuditService:
    if request.app.state.audits is None:
        raise HTTPException(503, "Set REVIEW_DATABASE_URL to enable the blind audit.")
    request.app.state.audits.ensure_ready()
    return request.app.state.audits


Service = Annotated[AuditService, Depends(get_service)]


@router.get("", response_model=list[OpenAudit])
def list_open(service: Service) -> list[OpenAudit]:
    return service.list_open()


@router.get("/{run_id}/next", response_model=AuditAssignment)
def assign(
    run_id: str,
    service: Service,
    grader: Annotated[GraderName, Query()],
    skip: Annotated[list[UUID], Query(max_length=600)] = [],
) -> AuditAssignment:
    try:
        return service.assign(run_id, grader, skip)
    except KeyError as error:
        raise HTTPException(404, "Unknown audit run.") from error
    except RunConflict as error:
        raise HTTPException(409, str(error)) from error


@router.get("/items/{item_id}/image", response_class=FileResponse)
def get_image(item_id: UUID, service: Service) -> FileResponse:
    try:
        image = service.get_image(item_id)
    except KeyError as error:
        raise HTTPException(404, "Unknown audit item.") from error
    if not image:
        raise HTTPException(404, "The source image is unavailable.")
    path, media_type = image
    return FileResponse(path, media_type=media_type, headers={"X-Content-Type-Options": "nosniff"})


@router.post("/items/{item_id}/grade", response_model=AuditProgress)
def save_grade(item_id: UUID, body: AuditGrade, service: Service) -> AuditProgress:
    try:
        return service.save_grade(item_id, body)
    except KeyError as error:
        raise HTTPException(404, "Unknown audit item.") from error
    except RunConflict as error:
        raise HTTPException(409, str(error)) from error
