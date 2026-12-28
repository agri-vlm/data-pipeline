"""Expose the review queue and decisions to the local console."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from src.reviews.schema import Priority, ReviewDecision, ReviewItem, ReviewKind, ReviewPage
from src.reviews.service import InvalidReview, ReviewService
from src.runs.schema import Identifier
from src.runs.store import RunConflict

router = APIRouter(prefix="/validation/reviews", tags=["reviews"])


def database_unavailable(request: Request, error: Exception) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "The review database is unavailable."})


def get_service(request: Request) -> ReviewService:
    if request.app.state.reviews is None:
        raise HTTPException(503, "Set REVIEW_DATABASE_URL to enable human review.")
    request.app.state.reviews.ensure_ready()
    return request.app.state.reviews


Service = Annotated[ReviewService, Depends(get_service)]


def get_item(review_id: UUID, service: Service) -> ReviewItem:
    item = service.repository.get(review_id)
    if not item:
        raise HTTPException(404, "Unknown review")
    return item


Item = Annotated[ReviewItem, Depends(get_item)]


@router.get("", response_model=ReviewPage)
def list_reviews(
    service: Service,
    run_id: Identifier | None = None,
    kind: ReviewKind | None = None,
    priority: Priority | None = None,
    status: Literal["pending", "resolved", "accepted", "rejected"] = "pending",
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    return service.repository.list_reviews(
        run_id=run_id, kind=kind, priority=priority, status=status, limit=limit, offset=offset
    )


router.add_api_route("/{review_id}", get_item, methods=["GET"], response_model=ReviewItem)


@router.get("/{review_id}/image", response_class=FileResponse)
def get_image(item: Item, service: Service):
    image = service.get_image(item)
    if not image:
        raise HTTPException(404, "The source image is unavailable.")
    path, media_type = image
    return FileResponse(path, media_type=media_type, headers={"X-Content-Type-Options": "nosniff"})


@router.patch("/{review_id}", response_model=ReviewItem)
def submit_decision(item: Item, body: ReviewDecision, service: Service):
    try:
        return service.decide(item, body)
    except InvalidReview as error:
        detail = error.detail if isinstance(error.detail, str) else [flag.model_dump() for flag in error.detail]
        raise HTTPException(422, detail) from error
    except RunConflict as error:
        raise HTTPException(409, str(error)) from error
    except OSError as error:
        raise HTTPException(503, "Cannot read the validation inputs.") from error
