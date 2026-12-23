import base64
import json

import httpx2
import pytest
from openai import OpenAI, RateLimitError
from pydantic import SecretStr

from src.inference.llm import ModelSettings
from src.inference.openai import OpenAITextModel, build_openai_model


class FakeOpenAIServer:
    """Answers the SDK's HTTP requests without a network and keeps the request bodies."""

    def __init__(self):
        self.requests = []
        self.status_code = 200
        self.body = response_body([{"type": "output_text", "text": "Đây là bệnh gì?", "annotations": []}])

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        return httpx2.Response(self.status_code, json=self.body)

    def model(self, **settings) -> OpenAITextModel:
        client = OpenAI(
            api_key="test-key", max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(self))
        )
        return OpenAITextModel(client, "gpt-6-luna", ModelSettings(model="openai/gpt-6-luna", **settings))


def response_body(content: list[dict], status: str = "completed", incomplete_details: dict | None = None) -> dict:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 0,
        "model": "gpt-6-luna",
        "status": status,
        "incomplete_details": incomplete_details,
        "output": [{"id": "msg_1", "type": "message", "role": "assistant", "status": status, "content": content}],
    }


@pytest.fixture
def server() -> FakeOpenAIServer:
    return FakeOpenAIServer()


def test_prompt_is_sent_and_the_text_returned(server):
    assert server.model().generate("Translate: What disease is this?") == "Đây là bệnh gì?"

    assert server.requests == [
        {
            "model": "gpt-6-luna",
            "input": [
                {"role": "user", "content": [{"type": "input_text", "text": "Translate: What disease is this?"}]}
            ],
            "store": False,
        }
    ]


def test_effort_and_priority_are_sent_when_configured(server):
    server.model(effort="low", priority="flex").generate("Translate this")

    assert server.requests[0]["reasoning"] == {"effort": "low"}
    assert server.requests[0]["service_tier"] == "flex"


def test_image_is_sent_as_a_data_url(server, tmp_path):
    image = tmp_path / "leaf.jpg"
    image.write_bytes(b"image bytes")

    server.model().generate("Describe this", image)

    assert server.requests[0]["input"][0]["content"][1] == {
        "type": "input_image",
        "detail": "auto",
        "image_url": "data:image/jpeg;base64," + base64.b64encode(b"image bytes").decode(),
    }


def test_unsupported_image_type_is_refused_before_the_call(server, tmp_path):
    image = tmp_path / "leaf.tiff"
    image.write_bytes(b"image bytes")

    with pytest.raises(ValueError, match="leaf.tiff"):
        server.model().generate("Describe this", image)
    assert server.requests == []


def test_truncated_response_is_an_error(server):
    server.body = response_body(
        [{"type": "output_text", "text": "Đây là", "annotations": []}], "incomplete", {"reason": "max_output_tokens"}
    )

    with pytest.raises(RuntimeError, match="max_output_tokens"):
        server.model().generate("Translate this")


def test_response_without_text_is_an_error(server):
    server.body = response_body([{"type": "refusal", "refusal": "I cannot help with that."}])

    with pytest.raises(RuntimeError, match="resp_1"):
        server.model().generate("Translate this")


def test_api_error_reaches_the_caller(server):
    server.status_code = 429
    server.body = {"error": {"message": "Rate limit reached", "code": "rate_limit_exceeded"}}

    with pytest.raises(RateLimitError):
        server.model().generate("Translate this")


@pytest.mark.parametrize("api_key", [None, SecretStr("")])
def test_missing_api_key_is_named(api_key):
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        build_openai_model("gpt-6-luna", ModelSettings(model="openai/gpt-6-luna"), api_key)


@pytest.mark.parametrize("setting", [{"effort": "extreme"}, {"priority": "urgent"}])
def test_unsupported_setting_is_refused_when_building(setting):
    settings = ModelSettings(model="openai/gpt-6-luna", **setting)

    with pytest.raises(ValueError):
        build_openai_model("gpt-6-luna", settings, SecretStr("test-key"))
