import asyncio
import json

import httpx2
import pytest
from pydantic import SecretStr
from pydantic_ai.direct import model_request
from pydantic_ai.messages import ModelRequest

from src.inference.model_factory import ProviderConfig, RoleModelConfig, build_models, build_providers

API_KEYS = {"openai": SecretStr("test-key")}


def build(provider_settings: dict, **roles: dict):
    provider_configs = {"openai": ProviderConfig(settings=provider_settings)}
    role_configs = {role: RoleModelConfig(**config) for role, config in roles.items()}
    providers = build_providers(provider_configs, role_configs, API_KEYS)
    return providers, build_models(provider_configs, role_configs, providers)


def test_roles_share_one_client_and_keep_their_own_settings():
    providers, models = build(
        {"openai_store": False, "thinking": "low"},
        translation={"model": "openai:gpt-6-luna"},
        judge={"model": "openai:gpt-6-luna", "settings": {"thinking": "high"}},
    )

    assert models["translation"].client is models["judge"].client is providers["openai"].client
    assert models["translation"].settings == {"openai_store": False, "thinking": "low"}
    assert models["judge"].settings == {"openai_store": False, "thinking": "high"}


def test_configured_settings_reach_the_request(monkeypatch):
    requests = []

    async def answer(transport, request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(await request.aread()))
        message = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "Đây là bệnh gì?", "annotations": []}],
        }
        body = {"id": "resp_1", "object": "response", "created_at": 0, "model": "gpt-6-luna", "status": "completed"}
        return httpx2.Response(200, json=body | {"output": [message]}, request=request)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", answer)
    _, models = build(
        {"openai_store": False}, translation={"model": "openai:gpt-6-luna", "settings": {"thinking": "low"}}
    )

    response = asyncio.run(model_request(models["translation"], [ModelRequest.user_text_prompt("Translate this")]))

    assert response.text == "Đây là bệnh gì?"
    assert requests[0]["model"] == "gpt-6-luna"
    assert requests[0]["store"] is False
    assert requests[0]["reasoning"]["effort"] == "low"


@pytest.mark.parametrize(
    ("role_config", "message"),
    [
        ({"model": ""}, "<provider>:<model-id>"),
        ({"model": "gpt-6-luna"}, "<provider>:<model-id>"),
        ({"model": "openai/gpt-6-luna"}, "<provider>:<model-id>"),
        ({"model": ":gpt-6-luna"}, "<provider>:<model-id>"),
        ({"model": "openai:"}, "<provider>:<model-id>"),
        ({"model": "anthropic:model-a"}, "'anthropic' is missing"),
        ({"model": "openai:gpt-6-luna", "settings": {"thinkng": "low"}}, "thinkng"),
    ],
)
def test_unusable_role_is_named(role_config, message):
    with pytest.raises(ValueError, match=rf"models\.judge: .*{message}"):
        build({}, judge=role_config)


def test_misspelled_provider_setting_is_named():
    with pytest.raises(ValueError, match=r"providers\.openai: .*openai_stor"):
        build({"openai_stor": False})


def test_unsupported_provider_is_named():
    with pytest.raises(ValueError, match=r"providers\.demo: unsupported"):
        build_providers({"demo": ProviderConfig()}, {}, {})


@pytest.mark.parametrize("api_key", [None, SecretStr("")])
def test_api_key_is_required_only_for_a_used_provider(api_key):
    provider_configs = {"openai": ProviderConfig()}

    assert build_providers(provider_configs, {}, {"openai": api_key}) == {}
    with pytest.raises(ValueError, match=r"providers\.openai: OPENAI_API_KEY"):
        build_providers(
            provider_configs, {"translation": RoleModelConfig(model="openai:gpt-6-luna")}, {"openai": api_key}
        )


@pytest.mark.parametrize(
    ("model", "settings", "setting"),
    [
        ("gpt-6-luna", {"top_k": 5}, "top_k"),
        ("gpt-6-luna", {"top_k": 5, "thinking": False}, "top_k"),
        ("gpt-6-luna", {"seed": 1}, "seed"),
        ("gpt-6-luna", {"top_p": 0.5}, "top_p"),
        ("gpt-6-luna", {"top_p": 0.5, "thinking": "low"}, "top_p"),
        ("gpt-6-luna", {"temperature": 0.5}, "temperature"),
        ("gpt-6-luna", {"top_p": 0.5, "thinking": False, "openai_reasoning_effort": "low"}, "thinking, top_p"),
        ("o3", {"top_p": 0.5, "thinking": False}, "top_p"),
        ("gpt-4.1", {"thinking": "low"}, "thinking"),
    ],
)
def test_setting_that_would_not_reach_the_provider_is_named(model, settings, setting):
    with pytest.raises(ValueError, match=rf"models\.judge: settings not sent to openai:{model}: {setting}$"):
        build({}, judge={"model": f"openai:{model}", "settings": settings})


def test_inherited_provider_setting_is_checked_against_the_role_model():
    with pytest.raises(ValueError, match=r"models\.judge: .*: top_p$"):
        build({"top_p": 0.5}, judge={"model": "openai:gpt-6-luna"})


@pytest.mark.parametrize(
    ("model", "settings"),
    [
        ("gpt-6-luna", {"top_p": 0.5, "temperature": 0.5, "thinking": False}),
        ("gpt-6-luna", {"top_p": 0.5, "openai_reasoning_effort": "none"}),
        ("gpt-4.1", {"top_p": 0.5}),
    ],
)
def test_sampling_settings_are_accepted_while_the_model_does_not_reason(model, settings):
    _, models = build({}, judge={"model": f"openai:{model}", "settings": settings})

    assert models["judge"].settings == settings
