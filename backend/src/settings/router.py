"""Read and save the model settings that the runtimes use."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from src.settings.schema import ModelsSettings, ModelsSettingsInput
from src.settings.service import SettingsService

router = APIRouter(prefix="/settings", tags=["settings"])


def get_service(request: Request) -> SettingsService:
    return request.app.state.settings


Service = Annotated[SettingsService, Depends(get_service)]


@router.get("/models", response_model=ModelsSettings)
def read_models(service: Service) -> ModelsSettings:
    return service.read_models()


@router.put("/models", response_model=ModelsSettings)
async def save_models(body: ModelsSettingsInput, service: Service) -> ModelsSettings:
    if any(provider.api_key is not None for provider in body.providers):
        raise HTTPException(422, "Saving API keys is not supported yet.")
    return await service.save_models(body)
