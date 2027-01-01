"""Adds up the tokens and the estimated cost of the model calls in one run."""

import math
from dataclasses import dataclass

from pydantic import BaseModel
from pydantic_ai.exceptions import ModelQuotaExceededError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.batch import BatchRequest, BatchResult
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
    """Prices in USD per million tokens, for live delivery and optionally for batch delivery."""

    input_price: float
    output_price: float
    batch_input_price: float | None = None
    batch_output_price: float | None = None

    def __post_init__(self) -> None:
        if self.input_price < 0 or self.output_price < 0:
            raise ValueError("Prices cannot be negative")
        # The cost of a run is saved as JSON, and JSON has no NaN or infinity.
        if not (math.isfinite(self.input_price) and math.isfinite(self.output_price)):
            raise ValueError("Prices must be finite numbers")
        if (self.batch_input_price is None) != (self.batch_output_price is None):
            raise ValueError("Batch prices need both an input and an output price, or neither")
        for price in (self.batch_input_price, self.batch_output_price):
            if price is not None and (price < 0 or not math.isfinite(price)):
                raise ValueError("Batch prices must be finite numbers and cannot be negative")

    def for_batch(self, ratio: float) -> "ModelPrice":
        """The price of one batch delivery: the explicit batch prices, else the live prices scaled by `ratio`."""
        if self.batch_input_price is not None and self.batch_output_price is not None:
            return ModelPrice(self.batch_input_price, self.batch_output_price)
        return ModelPrice(self.input_price * ratio, self.output_price * ratio)


class MeteredModel(WrapperModel):
    """A model that adds each response to `totals`, which all models of one run share.

    In batch delivery the usage is metered by the outer `CachedModel` on every response it
    returns, cache hit or miss, so a crash between the cache write and the checkpoint save
    cannot lose the tokens. This class only records quota errors on the batch decode path.
    """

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

    def batch_decode(self, result: BatchResult, request: BatchRequest) -> ModelResponse:
        """Decode one batch result. The usage is metered by the outer cache, not here."""
        try:
            return super().batch_decode(result, request)
        except ModelQuotaExceededError as error:
            self._find_total().quota_error = error.provider_error_code or "quota_exceeded"
            raise

    def meter_cached(self, key: str, response: ModelResponse, metered_keys: set[str]) -> None:
        """Add the usage of a cached response once per cache key, so a resume never counts it twice.

        Called by the outer `CachedModel` on every response it returns. The `metered_keys` set
        lives in the run checkpoint, so a crash after the cache write but before the checkpoint
        save is closed: on resume the cache hit meters the response here.
        """
        if key in metered_keys:
            return
        metered_keys.add(key)
        self._add(response)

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
