"""Run one calibration step at a time with the same files and locks as the CLI."""

from collections.abc import Iterator
from typing import Annotated

import duckdb
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic_ai.exceptions import ModelAPIError

from src.calibration.combination_runner import ProviderFailure
from src.calibration.run_directory import RunDirectory
from src.calibration.schema import CalibrationError, CalibrationRun, CalibrationStep, GradeSubmission
from src.calibration.service import CalibrationService
from src.datasets.store import DatasetConflict

router = APIRouter(prefix="/calibration", tags=["calibration"])


def get_service(
    request: Request,
    run_id: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,64}$")],
    selection_id: Annotated[str | None, Query(pattern="^[0-9a-f]{64}$")] = None,
) -> Iterator[CalibrationService]:
    state = request.app.state
    runtime = state.runtimes.current
    config = runtime.config
    root = config.app.data_dir / "calibration"
    directory = RunDirectory(root, run_id)
    try:
        saved = directory.read_state()
        if saved:
            pinned = saved["pins"].get("selection")
            if selection_id and selection_id != pinned:
                raise CalibrationError("This run already has a sample. Choose a new run ID.")
            selection_id = pinned
        if selection_id and config.translation:
            # Hold the shared dataset lock for the whole request so a concurrent
            # dataset delete cannot remove the selection mid-step.
            with state.datasets.lock():
                selection = state.datasets.get_selection(selection_id)
                if saved is None:
                    # The first step refuses a deleted dataset. Later steps keep working on it.
                    state.datasets.require_active(selection.dataset_id)
                translation = config.translation.model_copy(update={"source": selection.source})
                config = config.model_copy(update={"translation": translation})
                directory = RunDirectory(root, run_id, selection_id=selection_id, pair_ids=selection.pair_ids)
                try:
                    service = CalibrationService(config, runtime.calibration_models, directory)
                except CalibrationError as error:
                    raise HTTPException(503, str(error)) from error
                yield service
        else:
            try:
                service = CalibrationService(config, runtime.calibration_models, directory)
            except CalibrationError as error:
                raise HTTPException(503, str(error)) from error
            yield service
    except CalibrationError as error:
        if isinstance(error.__cause__, (ProviderFailure, ModelAPIError)):
            raise HTTPException(502, "A provider call failed. Retry this step.") from error
        raise HTTPException(409, str(error)) from error
    except (OSError, duckdb.Error) as error:
        raise HTTPException(503, "Check the configured inputs and calibration directory.") from error
    except DatasetConflict as error:
        raise HTTPException(409, str(error)) from error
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
