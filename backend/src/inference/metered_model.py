"""Adds up the tokens and the estimated cost of the model calls in one run."""

import math
from dataclasses import dataclass

from pydantic import BaseModel
from pydantic_ai.exceptions import ModelQuotaExceededError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings


class ModelUsage(BaseModel):
    """Totals of one model in one run. The cost is null when a call had no known price."""

    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = 0
    quota_error: str | None = None


@dataclass(frozen=True)
class ModelPrice:
    """Prices in USD per million tokens."""

    input_price: float
    output_price: float

    def __post_init__(self) -> None:
        if self.input_price < 0 or self.output_price < 0:
            raise ValueError("Prices cannot be negative")
        # JSON has no NaN or infinity, so a saved one stops the next API start.
        if not (math.isfinite(self.input_price) and math.isfinite(self.output_price)):
            raise ValueError("Prices must be finite numbers")


class MeteredModel(WrapperModel):
    """A model that adds each response to `totals`, which all models of one run share."""

    def __init__(self, wrapped: Model, totals: list[ModelUsage], price: ModelPrice | None) -> None:
        super().__init__(wrapped)
        self._totals = totals
        self._price = price

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        try:
            response = await super().request(messages, model_settings, model_request_parameters)
        except ModelQuotaExceededError as error:
            self._find_total().quota_error = error.provider_error_code or "quota_exceeded"
            raise
        self._add(response)
        return response

    def _find_total(self) -> ModelUsage:
        for total in self._totals:
            if total.model == self.model_name:
                return total
        self._totals.append(ModelUsage(model=self.model_name))
        return self._totals[-1]

    def _add(self, response: ModelResponse) -> None:
        total, usage, price = self._find_total(), response.usage, self._price
        total.quota_error = None
        total.input_tokens += usage.input_tokens
        total.output_tokens += usage.output_tokens
        if price is None:
            total.cost_usd = None
        elif total.cost_usd is not None:
            cost = usage.input_tokens * price.input_price + usage.output_tokens * price.output_price
            total.cost_usd += cost / 1_000_000
