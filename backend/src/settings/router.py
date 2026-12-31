"""Read, check and save the model settings that the runtimes use."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from src.runs.router import require_json
from src.settings.schema import ModelCheckInput, ModelCheckResult, ModelsSettings, ModelsSettingsInput
from src.settings.service import ActiveRuns, InvalidSettings, ModelCheckFailed, PolicyLoss, SettingsService

router = APIRouter(prefix="/settings", tags=["settings"])


def get_service(request: Request) -> SettingsService:
    return request.app.state.settings


Service = Annotated[SettingsService, Depends(get_service)]


@router.get("/models", response_model=ModelsSettings)
async def read_models(service: Service) -> ModelsSettings:
    # On the event loop, so a save cannot change the files and the runtime in the middle of the read.
    return service.read_models()


@router.put("/models", response_model=ModelsSettings)
async def save_models(body: ModelsSettingsInput, service: Service) -> ModelsSettings:
    try:
        return await service.save_models(body)
    except InvalidSettings as error:
        raise HTTPException(422, str(error)) from error
    except ModelCheckFailed as error:
        raise HTTPException(502, str(error)) from error
    except ActiveRuns as error:
        raise HTTPException(409, f"Wait for the active runs to finish: {error}") from error
    except PolicyLoss as error:
        raise HTTPException(409, str(error)) from error


@router.post("/models/check", response_model=ModelCheckResult, dependencies=[Depends(require_json)])
async def check_models(body: ModelCheckInput, service: Service) -> ModelCheckResult:
    try:
        return await service.check_models(body)
    except InvalidSettings as error:
        raise HTTPException(422, str(error)) from error
    except ModelCheckFailed as error:
        raise HTTPException(502, str(error)) from error
