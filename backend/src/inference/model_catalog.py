"""Asks each provider if the configured models exist for the current API key."""

import asyncio
from collections import defaultdict
from collections.abc import Mapping
from typing import Any, Literal

from openai import NotFoundError, OpenAIError
from pydantic import BaseModel
from pydantic_ai.providers import Provider

from src.inference.model_factory import RoleModelConfig

_TIMEOUT_SECONDS = 5


class ModelStatus(BaseModel):
    model: str
    roles: list[str]
    status: Literal["available", "not_found", "unknown"]
    error: str | None = None


class ModelCatalog:
    """Checks the models of the pipeline roles. The check uses no tokens."""

    def __init__(self, roles: Mapping[str, RoleModelConfig], providers: Mapping[str, Provider[Any]]) -> None:
        self._providers = providers
        self._roles: dict[str, list[str]] = defaultdict(list)
        for role, config in roles.items():
            self._roles[config.model].append(role)

    async def check_models(self) -> list[ModelStatus]:
        return await asyncio.gather(*(self._check(model, roles) for model, roles in self._roles.items()))

    async def _check(self, model: str, roles: list[str]) -> ModelStatus:
        provider_name, _, model_id = model.partition(":")
        client = self._providers[provider_name].client.with_options(timeout=_TIMEOUT_SECONDS, max_retries=0)
        try:
            answer = await client.models.retrieve(model_id)
        except NotFoundError:
            return ModelStatus(model=model_id, roles=roles, status="not_found")
        # The SDK raises a plain ValueError for an answer that is not valid JSON.
        except (OpenAIError, ValueError) as error:
            return ModelStatus(model=model_id, roles=roles, status="unknown", error=type(error).__name__)
        # The SDK returns the text of a web page, so a wrong base URL raises nothing.
        if getattr(answer, "id", None) is None:
            return ModelStatus(model=model_id, roles=roles, status="unknown", error="UnexpectedAnswer")
        return ModelStatus(model=model_id, roles=roles, status="available")


async def list_provider_models(provider: Provider[Any]) -> list[str]:
    """Ask one provider for its model names, sorted. The list uses no tokens."""
    client = provider.client.with_options(timeout=_TIMEOUT_SECONDS, max_retries=0)
    response = await client.models.list()
    return sorted(model.id for model in response.data)
