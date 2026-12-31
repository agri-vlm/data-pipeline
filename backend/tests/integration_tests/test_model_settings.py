"""Model settings on the console through HTTP, with a fake OpenAI provider at its HTTP boundary."""

import json
import logging
import stat

import duckdb
import httpx2
import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.app_config import app_config
from src.main import app

SETTINGS_URL = "/api/v1/settings/models"
TRANSLATION_URL = "/api/v1/translation"
YAML_MODEL = "openai:gpt-6-luna"
SAVED_MODEL = "openai:gpt-6-sol"
FAKE_KEY = "fake-test-key"
BATCH = {"run_id": "run1", "batch_id": "pilot"}
SAVE_BODY = {
    "providers": [{"name": "openai", "base_url": None}],
    "roles": [{"role": "translation", "model": SAVED_MODEL, "thinking": "high"}],
    "prices": {},
    "confirm_policy_loss": False,
}
SAVED_KEY = "fake-saved-key"
SAVE_KEY_BODY = SAVE_BODY | {"providers": [{"name": "openai", "base_url": None, "api_key": SAVED_KEY}]}
NEW_BASE_URL = "https://other-provider.example/v1"
SAVE_NEW_BASE_URL_BODY = SAVE_BODY | {"providers": [{"name": "openai", "base_url": NEW_BASE_URL}]}
SAVE_NEW_BASE_URL_WITH_KEY_BODY = SAVE_BODY | {
    "providers": [{"name": "openai", "base_url": NEW_BASE_URL, "api_key": SAVED_KEY}]
}


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    """A YAML file with one translation model, one env key, and translation inputs under tmp_path."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "app": {"data_dir": "."},
                "providers": {"openai": {"base_url": None, "settings": {"openai_store": False}}},
                "models": {"translation": {"model": YAML_MODEL, "settings": {"thinking": "low"}}},
                "glossary": {"path": "names.csv", "version": "v1"},
                "translation": {"source": "pairs.parquet", "policy_version": "locked", "prompt": "Translate."},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "names.csv").write_text("source,target\ntea,chè\n", encoding="utf-8")
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT id AS qa_id, 'image' AS image_id, 'leaf' AS split_group_id, 'val' AS split,
                   'diagnosis' AS question_category, question, answer,
                   'tea' AS crop, 'red leaf spot' AS disease, 'disease' AS category, 'UNKNOWN' AS severity
            FROM (VALUES
                ('a', 'What a', 'Red leaf spot'),
                ('b', 'What b', 'Red leaf spot')
            ) pairs(id, question, answer)
        """).write_parquet(str(tmp_path / "pairs.parquet"))
    monkeypatch.setattr(app_config.pipeline, "config_path", config_path)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr(FAKE_KEY))
    return config_path


@pytest.fixture
def provider(monkeypatch):
    """Fake OpenAI at the HTTP boundary. Record each request, including the key sent."""
    requests = []

    async def answer(transport, request: httpx2.Request):
        content = await request.aread()
        body = json.loads(content) if content else None
        requests.append({"method": request.method, "url": str(request.url), "body": body, "headers": request.headers})
        if request.method == "GET" and request.url.path.startswith("/v1/models/"):
            model_id = request.url.path.removeprefix("/v1/models/")
            model = {"id": model_id, "object": "model", "created": 0, "owned_by": "openai"}
            return httpx2.Response(200, json=model, request=request)
        if request.method == "POST" and request.url.path == "/v1/responses":
            output = {"question_vietnamese": "Bệnh gì?", "answer_vietnamese": "Đốm lá đỏ"}
            call = {
                "id": "fc_1",
                "type": "function_call",
                "call_id": "call_1",
                "name": body["tools"][0]["name"],
                "arguments": json.dumps(output, ensure_ascii=False),
                "status": "completed",
            }
            response = {
                "id": "resp_1",
                "object": "response",
                "created_at": 0,
                "model": body["model"],
                "status": "completed",
                "output": [call],
                "usage": {
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "total_tokens": 2,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            }
            return httpx2.Response(200, json=response, request=request)
        raise AssertionError(f"Unexpected provider request: {request.method} {request.url}")

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", answer)
    return requests


def model_requests(provider):
    return [
        request["body"] for request in provider if request["method"] == "POST" and request["url"].endswith("/responses")
    ]


def sent_keys(provider):
    return [
        request["headers"]["authorization"].removeprefix("Bearer ")
        for request in provider
        if request["url"].endswith("/responses")
    ]


def test_get_shows_the_yaml_translation_model(pipeline, provider):
    with TestClient(app) as client:
        response = client.get(SETTINGS_URL)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "providers": [{"name": "openai", "base_url": None, "key_source": "environment"}],
        "roles": [{"role": "translation", "model": YAML_MODEL, "thinking": "low"}],
        "prices": {},
        "override": "none",
        "active_policy_version": None,
    }


def test_put_changes_the_translation_model_without_a_restart(pipeline, provider):
    yaml_before = pipeline.read_bytes()
    with TestClient(app) as client:
        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text
        assert [request["model"] for request in model_requests(provider)] == ["gpt-6-luna"]

        response = client.put(SETTINGS_URL, json=SAVE_BODY)

        assert response.status_code == 200, response.text
        assert response.json()["roles"] == [{"role": "translation", "model": SAVED_MODEL, "thinking": "high"}]
        assert response.json()["override"] == "active"
        assert client.get(SETTINGS_URL).json()["roles"] == [
            {"role": "translation", "model": SAVED_MODEL, "thinking": "high"}
        ]

        # A run keeps its model, so the new model applies to a new run.
        translated = client.post(TRANSLATION_URL, json=BATCH | {"run_id": "run2", "pair_ids": ["b"]})
        assert translated.status_code == 200, translated.text
        requests = model_requests(provider)
        assert [request["model"] for request in requests] == ["gpt-6-luna", "gpt-6-sol"]
        assert requests[-1]["reasoning"]["effort"] == "high"

    assert pipeline.read_bytes() == yaml_before


def test_saved_model_survives_a_restart(pipeline, provider):
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json=SAVE_BODY)
        assert response.status_code == 200, response.text

    with TestClient(app) as client:
        response = client.get(SETTINGS_URL)
        assert response.status_code == 200, response.text
        assert response.json()["roles"] == [{"role": "translation", "model": SAVED_MODEL, "thinking": "high"}]
        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text
        assert [request["model"] for request in model_requests(provider)] == ["gpt-6-sol"]


def test_put_with_a_key_sends_it_to_the_provider(pipeline, provider):
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json=SAVE_KEY_BODY)
        assert response.status_code == 200, response.text
        assert response.json()["providers"] == [{"name": "openai", "base_url": None, "key_source": "saved"}]

        read = client.get(SETTINGS_URL)
        assert read.status_code == 200, read.text
        assert read.json()["providers"] == [{"name": "openai", "base_url": None, "key_source": "saved"}]

        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text

    assert sent_keys(provider) == [SAVED_KEY]


def test_saved_key_survives_a_restart(pipeline, provider):
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json=SAVE_KEY_BODY)
        assert response.status_code == 200, response.text

    with TestClient(app) as client:
        read = client.get(SETTINGS_URL)
        assert read.status_code == 200, read.text
        assert read.json()["providers"] == [{"name": "openai", "base_url": None, "key_source": "saved"}]
        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text

    assert sent_keys(provider) == [SAVED_KEY]


def test_put_without_a_key_keeps_the_saved_key(pipeline, provider):
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json=SAVE_KEY_BODY)
        assert response.status_code == 200, response.text

        response = client.put(SETTINGS_URL, json=SAVE_BODY)
        assert response.status_code == 200, response.text
        assert response.json()["providers"] == [{"name": "openai", "base_url": None, "key_source": "saved"}]

        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text

    assert sent_keys(provider) == [SAVED_KEY]


def test_settings_files_use_private_modes(pipeline, provider):
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json=SAVE_KEY_BODY)
        assert response.status_code == 200, response.text

    settings = pipeline.parent / "settings"
    assert stat.S_IMODE(settings.stat().st_mode) == 0o700
    assert stat.S_IMODE((settings / "models.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((settings / "api-keys.json").stat().st_mode) == 0o600


def test_a_saved_key_never_appears_in_a_response_or_a_log(pipeline, provider, caplog):
    caplog.set_level(logging.DEBUG)
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_KEY_BODY)
        assert saved.status_code == 200, saved.text
        read = client.get(SETTINGS_URL)
        assert read.status_code == 200, read.text
        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text

    for response in (saved, read, translated):
        assert SAVED_KEY not in response.text
    assert SAVED_KEY not in caplog.text


def test_a_wrong_shape_request_with_a_key_hides_the_key(pipeline, provider):
    body = {name: value for name, value in SAVE_KEY_BODY.items() if name != "roles"}
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json=body)

    assert response.status_code == 422
    assert SAVED_KEY not in response.text


def test_put_new_base_url_without_a_key_is_refused_when_the_env_key_is_current(pipeline, provider):
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json=SAVE_NEW_BASE_URL_BODY)
        read = client.get(SETTINGS_URL)

    assert response.status_code == 422, response.text
    assert [request for request in provider if request["url"].startswith(NEW_BASE_URL)] == []
    assert read.status_code == 200, read.text
    assert read.json() == {
        "providers": [{"name": "openai", "base_url": None, "key_source": "environment"}],
        "roles": [{"role": "translation", "model": YAML_MODEL, "thinking": "low"}],
        "prices": {},
        "override": "none",
        "active_policy_version": None,
    }


def test_put_new_base_url_without_a_key_is_refused_when_the_saved_key_is_current(pipeline, provider):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_KEY_BODY)
        assert saved.status_code == 200, saved.text
        before = client.get(SETTINGS_URL).json()
        response = client.put(SETTINGS_URL, json=SAVE_NEW_BASE_URL_BODY)
        read = client.get(SETTINGS_URL)

    assert response.status_code == 422, response.text
    assert [request for request in provider if request["url"].startswith(NEW_BASE_URL)] == []
    assert read.status_code == 200, read.text
    assert read.json() == before
    assert before["providers"] == [{"name": "openai", "base_url": None, "key_source": "saved"}]


def test_put_new_base_url_with_a_key_sends_the_key_only_to_that_server(pipeline, provider):
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json=SAVE_NEW_BASE_URL_WITH_KEY_BODY)
        assert response.status_code == 200, response.text
        assert response.json()["providers"] == [{"name": "openai", "base_url": NEW_BASE_URL, "key_source": "saved"}]

        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text

    assert provider
    assert all(request["url"].startswith(NEW_BASE_URL) for request in provider)
    assert sent_keys(provider) == [SAVED_KEY]
