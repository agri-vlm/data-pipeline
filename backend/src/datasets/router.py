"""Import curated snapshots and preview or confirm selections."""

from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Query, Request

from src.datasets.schema import DatasetSummary, SelectionRequest, SelectionSummary

router = APIRouter()


@router.post("/datasets/import", response_model=DatasetSummary)
def import_dataset(
    request: Request,
    data: Annotated[bytes, Body(media_type="application/octet-stream")],
    name: Annotated[str | None, Query(min_length=1, max_length=120)] = None,
):
    if request.headers.get("content-type", "").split(";")[0].lower() != "application/octet-stream":
        raise HTTPException(415, "Expected application/octet-stream")
    try:
        return request.app.state.datasets.import_dataset(data, name)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/datasets", response_model=list[DatasetSummary])
def list_datasets(request: Request):
    try:
        return request.app.state.datasets.list_datasets()
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post("/selections/preview", response_model=SelectionSummary)
def preview_selection(request: Request, selection: SelectionRequest):
    return select_pairs(request, selection, save=False)


@router.post("/selections", response_model=SelectionSummary)
def confirm_selection(request: Request, selection: SelectionRequest):
    return select_pairs(request, selection, save=True)


def select_pairs(request: Request, selection: SelectionRequest, *, save: bool):
    try:
        return request.app.state.datasets.select_pairs(selection, save=save)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
