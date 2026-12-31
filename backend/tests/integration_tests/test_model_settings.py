"""Model settings on the console through HTTP, with a fake OpenAI provider at its HTTP boundary."""

import asyncio
import json
import logging
import stat
import threading
import time
from types import SimpleNamespace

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
RUNS_URL = "/api/v1/runs"
YAML_MODEL = "openai:gpt-6-luna"
JUDGE_MODEL = "openai:gpt-5.5"
SAVED_MODEL = "openai:gpt-6-sol"
TARGET_MODEL = "openai:gpt-6.1-sol"
UNKNOWN_MODEL_ID = "gpt-6-unknown"
FAKE_KEY = "fake-test-key"
REFUSED_KEY = "fake-refused-key"
UNREACHABLE_HOST = "unreachable.example"
BATCH = {"run_id": "run1", "batch_id": "pilot"}
SAVE_BODY = {
    "providers": [{"name": "openai", "base_url": None}],
    "roles": [{"role": "translation", "model": SAVED_MODEL, "thinking": "high"}],
    "prices": {},
    "confirm_policy_loss": False,
}
SAVE_BOTH_BODY = SAVE_BODY | {
    "roles": [
        {"role": "translation", "model": SAVED_MODEL, "thinking": "high"},
        {"role": "judge_a", "model": JUDGE_MODEL, "thinking": "low"},
    ]
}
SAVE_TARGET_BODY = SAVE_BOTH_BODY | {
    "roles": [
        {"role": "translation", "model": TARGET_MODEL, "thinking": "high"},
        {"role": "judge_a", "model": JUDGE_MODEL, "thinking": "low"},
    ]
}
SAVED_KEY = "fake-saved-key"
SAVE_KEY_BODY = SAVE_BODY | {"providers": [{"name": "openai", "base_url": None, "api_key": SAVED_KEY}]}
NEW_BASE_URL = "https://other-provider.example/v1"
SAVE_NEW_BASE_URL_BODY = SAVE_BODY | {"providers": [{"name": "openai", "base_url": NEW_BASE_URL}]}
SAVE_NEW_BASE_URL_WITH_KEY_BODY = SAVE_BODY | {
    "providers": [{"name": "openai", "base_url": NEW_BASE_URL, "api_key": SAVED_KEY}]
}


def write_pipeline(tmp_path, monkeypatch, config):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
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
def pipeline(tmp_path, monkeypatch):
    """A YAML file with one translation model, one env key, and translation inputs under tmp_path."""
    return write_pipeline(
        tmp_path,
        monkeypatch,
        {
            "app": {"data_dir": "."},
            "providers": {"openai": {"base_url": None, "settings": {"openai_store": False}}},
            "models": {"translation": {"model": YAML_MODEL, "settings": {"thinking": "low"}}},
            "glossary": {"path": "names.csv", "version": "v1"},
            "translation": {"source": "pairs.parquet", "policy_version": "locked", "prompt": "Translate."},
        },
    )


@pytest.fixture
def validation_pipeline(tmp_path, monkeypatch):
    """A YAML file with a judge role and rules, so a run can start."""
    return write_pipeline(
        tmp_path,
        monkeypatch,
        {
            "app": {"data_dir": "."},
            "providers": {"openai": {"base_url": None, "settings": {"openai_store": False}}},
            "models": {
                "translation": {"model": YAML_MODEL, "settings": {"thinking": "low"}},
                "judge_a": {"model": JUDGE_MODEL, "settings": {"thinking": "low"}},
            },
            "glossary": {"path": "names.csv", "version": "v1"},
            "translation": {"source": "pairs.parquet", "policy_version": "locked", "prompt": "Translate."},
            "translation_rules": {"english_words": ["leaf"]},
            "validation": {"judge_roles": ["judge_a"], "policy_version": "locked", "judge_prompt": "Judge."},
        },
    )


@pytest.fixture
def provider_gate():
    """Pause a provider answer until the test releases it."""
    gate = SimpleNamespace(pause=False, entered=threading.Event(), release=threading.Event())
    yield gate
    gate.release.set()


@pytest.fixture
def provider(monkeypatch, provider_gate):
    """Fake OpenAI at the HTTP boundary. Record each request, including the key sent."""
    requests = []

    async def answer(transport, request: httpx2.Request):
        content = await request.aread()
        body = json.loads(content) if content else None
        requests.append({"method": request.method, "url": str(request.url), "body": body, "headers": request.headers})
        if request.url.host == UNREACHABLE_HOST:
            raise httpx2.ConnectError("Connection refused")
        if request.method == "GET" and request.url.path.startswith("/v1/models/"):
            if request.headers.get("authorization") == f"Bearer {REFUSED_KEY}":
                error = {"message": "Incorrect API key provided", "type": "invalid_request_error"}
                return httpx2.Response(401, json={"error": error | {"code": "invalid_api_key"}}, request=request)
            model_id = request.url.path.removeprefix("/v1/models/")
            if model_id == UNKNOWN_MODEL_ID:
                error = {"message": "The model does not exist", "type": "invalid_request_error"}
                return httpx2.Response(404, json={"error": error | {"code": "model_not_found"}}, request=request)
            model = {"id": model_id, "object": "model", "created": 0, "owned_by": "openai"}
            return httpx2.Response(200, json=model, request=request)
        if request.method == "POST" and request.url.path == "/v1/responses":
            if provider_gate.pause:
                provider_gate.entered.set()
                assert await asyncio.to_thread(provider_gate.release.wait, 5)
            output = {"question_vietnamese": "Bệnh gì?", "answer_vietnamese": "Đốm lá đỏ"}
            if '"vote"' in json.dumps(body["tools"]):
                output = {"vote": "pass", "reason": "Correct"}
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


def model_checks(provider):
    return [
        request["url"].split("/v1/models/")[-1]
        for request in provider
        if request["method"] == "GET" and "/v1/models/" in request["url"]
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


def save_baseline(client, tmp_path, body=SAVE_BODY):
    response = client.put(SETTINGS_URL, json=body)
    assert response.status_code == 200, response.text
    settings = tmp_path / "settings"
    return {
        "get": client.get(SETTINGS_URL).json(),
        "models": (settings / "models.json").read_bytes(),
        "keys": (settings / "api-keys.json").read_bytes(),
    }


def assert_saved_settings_unchanged(client, tmp_path, baseline):
    assert client.get(SETTINGS_URL).json() == baseline["get"]
    settings = tmp_path / "settings"
    assert (settings / "models.json").read_bytes() == baseline["models"]
    assert (settings / "api-keys.json").read_bytes() == baseline["keys"]


def assert_nothing_changed(client, provider, tmp_path, baseline):
    assert_saved_settings_unchanged(client, tmp_path, baseline)
    translated = client.post(TRANSLATION_URL, json=BATCH | {"run_id": "after-refusal", "pair_ids": ["a"]})
    assert translated.status_code == 200, translated.text
    assert model_requests(provider)[-1]["model"] == SAVED_MODEL.removeprefix("openai:")


REFUSED_SAVES = [
    pytest.param(
        SAVE_BODY | {"roles": [{"role": "translation", "model": f"openai:{UNKNOWN_MODEL_ID}", "thinking": None}]},
        ("models.translation", UNKNOWN_MODEL_ID),
        id="unknown-model",
    ),
    pytest.param(
        SAVE_BODY
        | {
            "providers": [{"name": "openai", "base_url": None, "api_key": REFUSED_KEY}],
            "roles": [{"role": "translation", "model": TARGET_MODEL, "thinking": "high"}],
        },
        ("providers.openai",),
        id="refused-key",
    ),
    pytest.param(
        SAVE_BODY | {"providers": [{"name": "openai", "base_url": None}, {"name": "demo", "base_url": None}]},
        ("providers.demo",),
        id="unknown-provider",
    ),
    pytest.param(
        SAVE_BODY | {"roles": [*SAVE_BODY["roles"], {"role": "ghost", "model": SAVED_MODEL, "thinking": "high"}]},
        ("models.ghost",),
        id="unknown-role",
    ),
    pytest.param(
        SAVE_BODY | {"roles": [{"role": "translation", "model": "openai:gpt-4.1", "thinking": "low"}]},
        ("models.translation", "thinking"),
        id="unsupported-thinking",
    ),
    pytest.param(
        SAVE_BOTH_BODY
        | {
            "roles": [
                {"role": "translation", "model": SAVED_MODEL, "thinking": "high"},
                {"role": "judge_a", "model": SAVED_MODEL, "thinking": "high"},
            ]
        },
        ("judge_a",),
        id="judge-equals-translation",
    ),
    pytest.param(
        SAVE_BODY | {"prices": {SAVED_MODEL: {"input_price": -1.0, "output_price": 2.0}}},
        ("prices", SAVED_MODEL),
        id="negative-price",
    ),
]


@pytest.mark.parametrize(("body", "expected"), REFUSED_SAVES)
def test_put_refuses_an_invalid_save_and_keeps_the_running_settings(
    validation_pipeline, provider, tmp_path, body, expected
):
    with TestClient(app, raise_server_exceptions=False) as client:
        baseline = save_baseline(client, tmp_path)
        response = client.put(SETTINGS_URL, json=body)

        assert response.status_code == 422, response.text
        for token in expected:
            assert token in response.text
        assert REFUSED_KEY not in response.text
        assert_nothing_changed(client, provider, tmp_path, baseline)


def test_put_returns_502_when_the_provider_cannot_be_reached(validation_pipeline, provider, tmp_path):
    body = SAVE_BODY | {
        "providers": [{"name": "openai", "base_url": f"https://{UNREACHABLE_HOST}/v1", "api_key": SAVED_KEY}],
        "roles": [{"role": "translation", "model": TARGET_MODEL, "thinking": "high"}],
    }
    with TestClient(app, raise_server_exceptions=False) as client:
        baseline = save_baseline(client, tmp_path)
        response = client.put(SETTINGS_URL, json=body)

        assert response.status_code == 502, response.text
        assert_nothing_changed(client, provider, tmp_path, baseline)


def test_put_returns_409_while_a_run_is_active(validation_pipeline, provider, provider_gate, tmp_path):
    with TestClient(app, raise_server_exceptions=False) as client:
        baseline = save_baseline(client, tmp_path, SAVE_BOTH_BODY)
        imported = client.post(
            "/api/v1/datasets/import",
            content=(tmp_path / "pairs.parquet").read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert imported.status_code == 200, imported.text
        selection = client.post(
            "/api/v1/selections",
            json={"dataset_id": imported.json()["dataset_id"], "sample_size": 2, "seed": 1, "method": "all"},
        )
        assert selection.status_code == 200, selection.text
        provider_gate.pause = True
        started = client.post(
            RUNS_URL,
            json={
                "run_id": "active-run",
                "selection_id": selection.json()["selection_id"],
                "mode": "dry_run",
                "processing_size": 1,
                "auto_repair": False,
            },
        )
        assert started.status_code == 200, started.text
        assert provider_gate.entered.wait(5)

        response = client.put(SETTINGS_URL, json=SAVE_TARGET_BODY)

        assert response.status_code == 409, response.text
        assert "active-run" in response.text
        assert_saved_settings_unchanged(client, tmp_path, baseline)

        provider_gate.pause = False
        provider_gate.release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            summary = client.get(f"{RUNS_URL}/active-run").json()
            if summary["status"] != "running":
                break
        assert summary["status"] == "completed", summary
        translation_models = [
            request["model"]
            for request in model_requests(provider)
            if request["model"] != JUDGE_MODEL.removeprefix("openai:")
        ]
        assert translation_models == ["gpt-6-sol", "gpt-6-sol"]
        assert_nothing_changed(client, provider, tmp_path, baseline)

        retried = client.put(SETTINGS_URL, json=SAVE_TARGET_BODY)
        assert retried.status_code == 200, retried.text
        assert retried.json()["roles"][0] == {"role": "translation", "model": TARGET_MODEL, "thinking": "high"}


def test_put_checks_only_the_changed_model(validation_pipeline, provider):
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.put(SETTINGS_URL, json=SAVE_BOTH_BODY)

        assert response.status_code == 200, response.text
    assert model_checks(provider) == ["gpt-6-sol"]
    assert model_requests(provider) == []


def test_put_with_no_changes_asks_the_provider_nothing(validation_pipeline, provider):
    with TestClient(app, raise_server_exceptions=False) as client:
        first = client.put(SETTINGS_URL, json=SAVE_BOTH_BODY)
        assert first.status_code == 200, first.text
        requests_before = len(provider)

        second = client.put(SETTINGS_URL, json=SAVE_BOTH_BODY)

        assert second.status_code == 200, second.text
    assert provider[requests_before:] == []
