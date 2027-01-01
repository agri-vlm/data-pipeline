import asyncio
import tracemalloc
from contextlib import closing

import pytest
from pydantic_ai.direct import model_request
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RequestUsage

from src.inference.cached_model import CachedModel, ResponseStore, StoredResponse
from src.translation.schema import TranslatedPair
from src.validation.judges import JudgePanel


class FakeProvider:
    """Counts the paid calls and answers each with its number."""

    def __init__(self, failures: int = 0) -> None:
        self.paid_calls = 0
        self._failures = failures

    async def answer(self, messages: list, info: AgentInfo) -> ModelResponse:
        self.paid_calls += 1
        number = self.paid_calls
        await asyncio.sleep(0.01)
        if number <= self._failures:
            raise ConnectionError("provider is down")
        return ModelResponse(parts=[TextPart(f"answer {number}")], usage=RequestUsage(input_tokens=7, output_tokens=3))

    def build_model(self, **options) -> FunctionModel:
        return FunctionModel(self.answer, model_name="fake-model", **options)


async def ask(model: Model, prompt: str = "Translate this", **options) -> str:
    response = await model_request(model, [ModelRequest.user_text_prompt(prompt)], **options)
    return response.text


@pytest.fixture
def store(tmp_path):
    with closing(ResponseStore(tmp_path / "responses.jsonl")) as responses:
        yield responses


def test_identical_call_is_paid_once_and_keeps_the_original_cost(store):
    provider = FakeProvider()
    model = CachedModel(provider.build_model(), store)

    answers = [asyncio.run(ask(model)), asyncio.run(ask(model))]

    assert answers == ["answer 1", "answer 1"]
    assert provider.paid_calls == 1
    paid, hit = model.calls
    assert (paid.was_cached, hit.was_cached) == (False, True)
    assert (hit.key, hit.model, hit.input_tokens, hit.output_tokens) == (paid.key, "fake-model", 7, 3)
    assert hit.latency_seconds == paid.latency_seconds >= 0.01


def test_judge_panel_pays_once_for_each_replicate(store):
    provider = FakeProvider()

    async def vote(messages: list, info: AgentInfo) -> ModelResponse:
        answer = await provider.answer(messages, info)
        arguments = {"vote": "pass", "reason": answer.parts[0].content, "correction": None}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, arguments)])

    pair = TranslatedPair(
        pair_id="pair-1",
        image_id="image-1",
        question_english="What is this?",
        answer_english="Rust",
        question_vietnamese="Đây là gì?",
        answer_vietnamese="Bệnh gỉ sắt",
        question_type="open",
        image_reference="image-1.jpg",
        group_id="leaf-1",
        split="train",
        labels={"crop": "coffee", "disease": "rust", "category": "disease", "severity": "mild"},
        run_id="run-1",
        batch_id="batch-1",
        attempt=1,
    )

    def run_panel(prompt: str) -> list[str]:
        judges = {
            role: CachedModel(FunctionModel(vote, model_name="fake-judge"), store, replicate=role)
            for role in ("judge_a", "judge_b", "judge_c")
        }
        return [ballot.reason for ballot in asyncio.run(JudgePanel(judges, prompt).evaluate(pair))]

    first, second = run_panel("Judge the translation."), run_panel("Judge the translation.")

    assert first == second
    assert len(set(first)) == 3
    assert provider.paid_calls == 3
    run_panel("Judge it strictly.")
    assert provider.paid_calls == 6


def test_responses_survive_a_restart_after_a_partly_written_line(tmp_path):
    provider = FakeProvider()
    path = tmp_path / "responses.jsonl"
    with closing(ResponseStore(path)) as store:
        asyncio.run(ask(CachedModel(provider.build_model(), store), "first"))
    with path.open("ab") as file:
        file.write('{"key": "torn", "response": "Đ'.encode()[:-1])

    with closing(ResponseStore(path)) as store:
        model = CachedModel(provider.build_model(), store)
        assert asyncio.run(ask(model, "second")) == "answer 2"
        assert asyncio.run(ask(model, "second")) == "answer 2"
    with closing(ResponseStore(path)) as store:
        restarted = CachedModel(provider.build_model(), store)
        assert asyncio.run(ask(restarted, "first")) == "answer 1"
        assert asyncio.run(ask(restarted, "second")) == "answer 2"
    assert provider.paid_calls == 2


def test_reopening_large_cache_does_not_load_all_responses_into_memory(tmp_path):
    path = tmp_path / "responses.jsonl"
    text = "x" * 65536
    with closing(ResponseStore(path)) as store:
        for number in range(128):
            response = ModelResponse(parts=[TextPart(f"{number} {text}")])
            store.put(str(number), StoredResponse(response, 1.0, "fake-model"))

    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        with closing(ResponseStore(path)) as reopened:
            current, peak = tracemalloc.get_traced_memory()
            allocated = current - before if tracing else peak
            assert allocated < path.stat().st_size // 2
            for number in (127, 0, 63):
                assert reopened.get(str(number)).response.text == f"{number} {text}"
    finally:
        if not tracing:
            tracemalloc.stop()


def test_latest_response_wins_even_after_a_restart(tmp_path):
    path = tmp_path / "responses.jsonl"
    with closing(ResponseStore(path)) as store:
        for text in ("first", "second"):
            store.put("key", StoredResponse(ModelResponse(parts=[TextPart(text)]), 1.0, "fake-model"))
            assert store.get("key").response.text == text
    with closing(ResponseStore(path)) as reopened:
        assert reopened.get("key").response.text == "second"


def test_identical_calls_in_flight_cost_one_paid_call(store):
    provider = FakeProvider()

    async def ask_together() -> list[str]:
        return await asyncio.gather(*(ask(CachedModel(provider.build_model(), store)) for _ in range(3)))

    assert asyncio.run(ask_together()) == ["answer 1"] * 3
    assert provider.paid_calls == 1


def test_failed_call_is_not_stored(store):
    provider = FakeProvider(failures=1)
    model = CachedModel(provider.build_model(), store)

    with pytest.raises(ConnectionError):
        asyncio.run(ask(model))

    assert model.calls == []
    assert asyncio.run(ask(model)) == "answer 2"


@pytest.mark.parametrize(
    "change",
    [
        {"prompt": "Translate that"},
        {"replicate": "2"},
        {"model_settings": {"temperature": 0.5}},
        {"instructions": "Be brief."},
        {"output_tool": "other_result"},
        {"settings": {"temperature": 0.5}},
    ],
)
def test_call_that_differs_is_paid_again(store, change):
    provider = FakeProvider()

    def run(prompt="Translate this", replicate="", settings=None, instructions=None, output_tool="result", **options):
        model = CachedModel(provider.build_model(settings=settings), store, replicate=replicate)
        parameters = ModelRequestParameters(output_tools=[ToolDefinition(name=output_tool)])
        request = ModelRequest([UserPromptPart(prompt)], instructions=instructions)
        asyncio.run(model_request(model, [request], model_request_parameters=parameters, **options))

    run()
    run()
    run(**change)

    assert provider.paid_calls == 2
