"""Run one calibration step at a time with the same files and locks as the CLI."""

from collections.abc import Iterator
from typing import Annotated

import duckdb
from fastapi import APIRouter, Depends, HTTPException, Path, Request

from src.calibration.combination_runner import ProviderFailure
from src.calibration.run_directory import RunDirectory
from src.calibration.schema import CalibrationError, CalibrationRun, CalibrationStep, GradeSubmission
from src.calibration.service import CalibrationService

router = APIRouter(prefix="/calibration", tags=["calibration"])


def get_service(
    request: Request, run_id: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
) -> Iterator[CalibrationService]:
    state = request.app.state
    try:
        service = CalibrationService(
            state.pipeline_config, state.calibration_models, RunDirectory(state.calibration_root, run_id)
        )
    except CalibrationError as error:
        raise HTTPException(503, str(error)) from error
    try:
        yield service
    except CalibrationError as error:
        if isinstance(error.__cause__, ProviderFailure):
            raise HTTPException(502, "A provider call failed. Retry this step.") from error
        raise HTTPException(409, str(error)) from error
    except (OSError, duckdb.Error) as error:
        raise HTTPException(503, "Check the configured inputs and calibration directory.") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


Service = Annotated[CalibrationService, Depends(get_service)]


@router.get("/{run_id}", response_model=CalibrationRun)
def read_run(service: Service) -> CalibrationRun:
    return service.read_run()


@router.put("/{run_id}/grades", response_model=CalibrationRun)
def save_grades(submission: GradeSubmission, service: Service) -> CalibrationRun:
    return service.save_grades(submission)


@router.post("/{run_id}/{step}", response_model=CalibrationRun)
async def run_step(step: CalibrationStep, request: Request, service: Service) -> CalibrationRun:
    # A cross-origin HTML form must never start paid inference.
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Use application/json to start a step.")
    return await service.run_step(step)
