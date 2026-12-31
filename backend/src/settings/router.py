"""Read and save the model choices that the runtimes use."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from src.settings.schema import ModelsSettings, ModelsSettingsInput
from src.settings.service import ActiveRuns, SettingsService

router = APIRouter(prefix="/settings", tags=["settings"])


def get_service(request: Request) -> SettingsService:
    return request.app.state.settings


Service = Annotated[SettingsService, Depends(get_service)]


@router.get("/models", response_model=ModelsSettings)
async def read_models(service: Service) -> ModelsSettings:
    # On the event loop, so a save cannot change the file and the runtime in the middle of the read.
    return service.read_models()


@router.put("/models", response_model=ModelsSettings)
async def save_models(body: ModelsSettingsInput, service: Service) -> ModelsSettings:
    try:
        return await service.save_models(body)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except ActiveRuns as error:
        raise HTTPException(409, f"Wait for the active runs to finish: {error}") from error
