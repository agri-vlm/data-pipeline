import asyncio

import pytest
from pydantic import TypeAdapter
from pydantic_ai.direct import model_request
from pydantic_ai.exceptions import ModelHTTPError, ModelQuotaExceededError
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart
from pydantic_ai.models.batch import BatchRequest, BatchResult
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from src.inference.metered_model import MeteredModel, ModelPrice, ModelUsage


def build_model(name: str = "luna", error: Exception | None = None) -> FunctionModel:
    def answer(messages, info):
        if error:
            raise error
        return ModelResponse(parts=[TextPart("Đạt")], usage=RequestUsage(input_tokens=1000, output_tokens=200))

    return FunctionModel(answer, model_name=name)


def ask(model: MeteredModel) -> None:
    asyncio.run(model_request(model, [ModelRequest.user_text_prompt("Judge this")]))


def test_roles_with_one_model_share_a_total():
    totals = []
    price = ModelPrice(input_price=0.1, output_price=0.5)
    for name in ("luna", "luna", "sol"):
        ask(MeteredModel(build_model(name), totals, price))

    assert [(total.model, total.input_tokens, total.output_tokens) for total in totals] == [
        ("luna", 2000, 400),
        ("sol", 1000, 200),
    ]
    assert totals[0].cost_usd == pytest.approx(0.0004)


def test_one_call_without_a_price_makes_the_cost_unknown():
    totals = []
    ask(MeteredModel(build_model(), totals, None))
    ask(MeteredModel(build_model(), totals, ModelPrice(1, 1)))

    assert totals == [ModelUsage(model="luna", input_tokens=2000, output_tokens=400, cost_usd=None)]


def test_quota_error_stays_until_a_call_succeeds():
    totals = []
    error = ModelHTTPError.for_category(
        ModelQuotaExceededError, status_code=429, model_name="luna", provider_error_code="credit_balance_exhausted"
    )
    with pytest.raises(ModelQuotaExceededError):
        ask(MeteredModel(build_model(error=error), totals, None))
    assert totals[0].quota_error == "credit_balance_exhausted"

    ask(MeteredModel(build_model(), totals, None))
    assert totals[0].quota_error is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("input_price", float("nan"), id="nan-input"),
        pytest.param("input_price", float("inf"), id="inf-input"),
        pytest.param("output_price", float("nan"), id="nan-output"),
        pytest.param("output_price", float("inf"), id="inf-output"),
    ],
)
def test_model_price_refuses_a_price_that_is_not_finite(field, value):
    prices = {"input_price": 1.0, "output_price": 1.0}
    prices[field] = value
    with pytest.raises(ValueError, match="finite"):
        ModelPrice(**prices)


def test_model_price_refuses_a_single_batch_price():
    with pytest.raises(ValueError, match="both an input and an output"):
        ModelPrice(input_price=1.0, output_price=1.0, batch_input_price=0.5)
    with pytest.raises(ValueError, match="both an input and an output"):
        ModelPrice(input_price=1.0, output_price=1.0, batch_output_price=0.5)


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf")])
def test_model_price_refuses_a_batch_price_that_is_negative_or_not_finite(value):
    with pytest.raises(ValueError, match="Batch prices"):
        ModelPrice(input_price=1.0, output_price=1.0, batch_input_price=value, batch_output_price=1.0)


def test_for_batch_prefers_the_explicit_batch_prices():
    price = ModelPrice(input_price=1.0, output_price=2.0, batch_input_price=0.25, batch_output_price=0.75)
    assert price.for_batch(0.5) == ModelPrice(input_price=0.25, output_price=0.75)


def test_for_batch_scales_the_live_prices_without_explicit_batch_prices():
    price = ModelPrice(input_price=1.0, output_price=2.0)
    assert price.for_batch(0.5) == ModelPrice(input_price=0.5, output_price=1.0)


def decode(model: MeteredModel, custom_id: str, usage: RequestUsage) -> ModelResponse:
    body = (
        TypeAdapter(ModelResponse)
        .dump_json(ModelResponse(parts=[TextPart("Đạt")], usage=usage, model_name=model.model_name))
        .decode()
    )
    result = BatchResult(custom_id=custom_id, status="succeeded", body=body)
    return model.batch_decode(result, BatchRequest(custom_id=custom_id, messages=[]))


def test_meter_cached_counts_each_cache_key_once():
    totals = []
    model = MeteredModel(build_model(), totals, ModelPrice(1.0, 1.0))
    metered_keys: set[str] = set()
    usage = RequestUsage(input_tokens=1000, output_tokens=200)
    response = ModelResponse(parts=[TextPart("Đạt")], usage=usage, model_name="luna")

    model.meter_cached("key-one", response, metered_keys)
    model.meter_cached("key-one", response, metered_keys)  # A resume reads the same cache entry again.
    model.meter_cached("key-two", response, metered_keys)

    assert len(totals) == 1
    total = totals[0]
    assert (total.model, total.input_tokens, total.output_tokens) == ("luna", 2000, 400)
    assert metered_keys == {"key-one", "key-two"}
    assert total.cost_usd == pytest.approx(0.0024)


def test_batch_decode_records_a_quota_error():
    class QuotaModel(FunctionModel):
        def batch_decode(self, result, request):
            raise ModelHTTPError.for_category(
                ModelQuotaExceededError,
                status_code=429,
                model_name=self.model_name,
                provider_error_code="credit_balance_exhausted",
            )

    totals = []
    model = MeteredModel(QuotaModel(lambda messages, info: None, model_name="luna"), totals, None)
    with pytest.raises(ModelQuotaExceededError):
        decode(model, "one", RequestUsage(input_tokens=1, output_tokens=1))
    assert totals[0].quota_error == "credit_balance_exhausted"
    assert totals[0].input_tokens == 0
