"""Model settings on the console through HTTP, with a fake OpenAI provider at its HTTP boundary."""

import asyncio
import hashlib
import json
import logging
import stat
import threading
import time
import traceback
from types import SimpleNamespace

import duckdb
import httpx2
import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.app_config import app_config
from src.calibration import __main__ as calibration_commands
from src.main import app
from src.runs.policy import hash_json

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
WEB_PAGE_HOST = "web-page.example"
INVALID_JSON_HOST = "invalid-json.example"
UNREACHABLE_HOST = "unreachable.example"
INVALID_BASE_URLS = {
    "port": "http://localhost:80o0/v1",
    "ipv6": "http://[::1/v1",
    "scheme": "localhost:8000/v1",
    "tab": "https://other-provider.example/\tv1",
    "space": "https://other provider.example/v1",
}
MALFORMED_MODEL_LISTS = {
    "empty-model-list.example": {},
    "null-model-list.example": {"data": None},
    "model-without-id.example": {"data": [{"object": "model"}]},
}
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
PIPELINE_CONFIG_URL = "/api/v1/pipeline/config"
POLICY_VERSION = "locked"
PILOT_RUN_ID = "pilot"
SAVE_KEY_AND_PRICE_BODY = SAVE_KEY_BODY | {"prices": {SAVED_MODEL: {"input_price": 1.0, "output_price": 2.0}}}
YAML_ROLES = [
    {"role": "translation", "model": YAML_MODEL, "thinking": "low"},
    {"role": "judge_a", "model": JUDGE_MODEL, "thinking": "low"},
]
SAVE_BOTH_BODY_CONFIRMED = SAVE_BOTH_BODY | {"confirm_policy_loss": True}
KEEP_POLICY_BODY = {
    "providers": [{"name": "openai", "base_url": None}],
    "roles": YAML_ROLES,
    "prices": {},
    "confirm_policy_loss": False,
}
KEEP_POLICY_KEY_BODY = KEEP_POLICY_BODY | {"providers": [{"name": "openai", "base_url": None, "api_key": SAVED_KEY}]}
KEEP_POLICY_PRICE_BODY = KEEP_POLICY_BODY | {"prices": {YAML_MODEL: {"input_price": 1.0, "output_price": 2.0}}}
CHECK_URL = f"{SETTINGS_URL}/check"
ENTERED_KEY = "fake-entered-key"
LISTED_MODEL_IDS = ["gpt-6-sol", "gpt-5.5", "gpt-6-luna"]
SORTED_MODEL_IDS = ["gpt-5.5", "gpt-6-luna", "gpt-6-sol"]
CHECK_DEFAULT_BODY = {"provider": "openai", "base_url": None}
CHECK_NEW_BASE_URL_BODY = {"provider": "openai", "base_url": NEW_BASE_URL}
CHECK_NEW_BASE_URL_WITH_KEY_BODY = CHECK_NEW_BASE_URL_BODY | {"api_key": ENTERED_KEY}
PRICED_CANDIDATES = {
    "alpha": (YAML_MODEL, 5.0, 10.0),
    "beta": (JUDGE_MODEL, 2.0, 4.0),
    "gamma": ("openai:gamma", 6.0, 12.0),
    "delta": ("openai:delta", 8.0, 16.0),
    "luna": ("openai:luna", 9.0, 18.0),
}
CANDIDATE_PRICES = {
    model: {"input_price": input_price, "output_price": output_price}
    for model, input_price, output_price in PRICED_CANDIDATES.values()
}
SAVED_TRANSLATION_PRICE = {YAML_MODEL: {"input_price": 3.0, "output_price": 7.0}}
SAVE_TRANSLATION_PRICE_BODY = KEEP_POLICY_BODY | {"prices": SAVED_TRANSLATION_PRICE}
CALIBRATION_URL = "/api/v1/calibration/run1"


def write_pipeline(tmp_path, monkeypatch, config, config_path=None):
    config_path = config_path or tmp_path / "config.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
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


def candidate(name: str) -> dict:
    return {"name": name, "model": f"openai:{name}", "input_price": 1.0, "output_price": 1.0}


CALIBRATION = {
    "translators": [candidate("alpha")],
    "judges": [candidate("beta"), candidate("gamma"), candidate("delta")],
    "held_out_share": 0.25,
    "fold_count": 3,
    "seed": 1,
    "bootstrap_resamples": 200,
    "min_pass_votes_options": [2, 3],
    "baseline": {"translator": candidate("luna"), "judges": [candidate("luna")] * 3},
    "refinement_models": {
        "translator": candidate("alpha"),
        "judges": [candidate("beta"), candidate("gamma"), candidate("delta")],
    },
    "refinement_sample_size": 6,
    "thresholds": {
        "agreement_floor": 0.8,
        "recall_floor": 0.4,
        "missed_error_ceiling": 0.3,
        "human_share_ceiling": 0.2,
        "recall_margin": 0.1,
        "missed_error_margin": 0.1,
        "refinement_error_ceiling": 0.1,
    },
}


def full_config(tmp_path, calibration: dict) -> dict:
    """Every section that a run and a calibration need."""
    return {
        "app": {"data_dir": str(tmp_path)},
        "providers": {"openai": {"base_url": None, "settings": {"openai_store": False}}},
        "models": {
            "translation": {"model": YAML_MODEL, "settings": {"thinking": "low"}},
            "judge_a": {"model": JUDGE_MODEL, "settings": {"thinking": "low"}},
        },
        "glossary": {"path": str(tmp_path / "names.csv"), "version": "v1"},
        "translation": {
            "source": str(tmp_path / "pairs.parquet"),
            "policy_version": POLICY_VERSION,
            "prompt": "Translate.",
        },
        "translation_rules": {"english_words": ["leaf"]},
        "validation": {"judge_roles": ["judge_a"], "policy_version": POLICY_VERSION, "judge_prompt": "Judge."},
        "calibration": calibration,
    }


@pytest.fixture
def policy_pipeline(tmp_path, monkeypatch):
    """A locked.yaml with a completed final test, so the policy is active."""
    run_directory = tmp_path / "calibration" / PILOT_RUN_ID
    config_path = run_directory / "locked.yaml"
    write_pipeline(tmp_path, monkeypatch, full_config(tmp_path, CALIBRATION), config_path=config_path)
    state = {
        "pins": {"glossary": hash_json(["v1", [("tea", "chè")]])},
        "final": {"failures": [], "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest()},
    }
    (run_directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
    return config_path


def priced_candidate(name: str) -> dict:
    model, input_price, output_price = PRICED_CANDIDATES[name]
    return {"name": name, "model": model, "input_price": input_price, "output_price": output_price}


def priced_calibration() -> dict:
    """The calibration section with candidate models that match the pipeline models, and distinct prices."""
    return CALIBRATION | {
        "translators": [priced_candidate("alpha")],
        "judges": [priced_candidate(name) for name in ("beta", "gamma", "delta")],
        "baseline": {"translator": priced_candidate("luna"), "judges": [priced_candidate("luna")] * 3},
        "refinement_models": {
            "translator": priced_candidate("alpha"),
            "judges": [priced_candidate(name) for name in ("beta", "gamma", "delta")],
        },
    }


@pytest.fixture
def calibration_pipeline(tmp_path, monkeypatch):
    """A YAML file with calibration candidates that share the pipeline models, and 12 grouped pairs."""
    config_path = write_pipeline(tmp_path, monkeypatch, full_config(tmp_path, priced_calibration()))
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT 'p' || id AS qa_id, 'img' || id AS image_id, 'leaf' || id AS split_group_id, 'val' AS split,
                   'diagnosis' AS question_category, 'What ' || id AS question, 'Red leaf spot' AS answer,
                   'tea' AS crop, 'red leaf spot' AS disease, 'disease' AS category, 'UNKNOWN' AS severity
            FROM (VALUES (1), (2), (3), (4), (5), (6), (7), (8), (9), (10), (11), (12)) pairs(id)
        """).write_parquet(str(tmp_path / "pairs.parquet"))
    return config_path


@pytest.fixture
def provider_gate():
    """Pause a model answer or the check of one model, and set the token counts of an answer."""
    gate = SimpleNamespace(
        pause=False,
        entered=threading.Event(),
        release=threading.Event(),
        paused_check=None,
        check_entered=threading.Event(),
        check_release=threading.Event(),
        usage={"input_tokens": 1, "output_tokens": 1},
    )
    yield gate
    gate.release.set()
    gate.check_release.set()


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
        if request.url.host == WEB_PAGE_HOST:
            return httpx2.Response(200, html="<html>Not a provider</html>", request=request)
        if request.url.host == INVALID_JSON_HOST:
            headers = {"content-type": "application/json"}
            return httpx2.Response(200, content=b"{not json", headers=headers, request=request)
        if request.method == "GET" and request.url.path == "/v1/models":
            if request.url.host in MALFORMED_MODEL_LISTS:
                return httpx2.Response(200, json=MALFORMED_MODEL_LISTS[request.url.host], request=request)
            if request.headers.get("authorization") == f"Bearer {REFUSED_KEY}":
                error = {"message": "Incorrect API key provided", "type": "invalid_request_error"}
                return httpx2.Response(401, json={"error": error | {"code": "invalid_api_key"}}, request=request)
            data = [
                {"id": model_id, "object": "model", "created": 0, "owned_by": "openai"} for model_id in LISTED_MODEL_IDS
            ]
            return httpx2.Response(200, json={"object": "list", "data": data}, request=request)
        if request.method == "GET" and request.url.path.startswith("/v1/models/"):
            if request.headers.get("authorization") == f"Bearer {REFUSED_KEY}":
                error = {"message": "Incorrect API key provided", "type": "invalid_request_error"}
                return httpx2.Response(401, json={"error": error | {"code": "invalid_api_key"}}, request=request)
            model_id = request.url.path.removeprefix("/v1/models/")
            if model_id == provider_gate.paused_check:
                provider_gate.check_entered.set()
                assert await asyncio.to_thread(provider_gate.check_release.wait, 5)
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
                    "input_tokens": provider_gate.usage["input_tokens"],
                    "output_tokens": provider_gate.usage["output_tokens"],
                    "total_tokens": provider_gate.usage["input_tokens"] + provider_gate.usage["output_tokens"],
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


@pytest.mark.parametrize("thinking", [True, False, None])
def test_every_yaml_thinking_value_survives_a_save(pipeline, provider, thinking):
    """The YAML turns thinking on or off with a boolean, or leaves it to the model."""
    settings = {} if thinking is None else {"thinking": thinking}
    edit_yaml(pipeline, lambda config: config["models"]["translation"].update({"settings": settings}))
    with TestClient(app, raise_server_exceptions=False) as client:
        shown = client.get(SETTINGS_URL)
        assert shown.status_code == 200, shown.text
        assert shown.json()["roles"] == [{"role": "translation", "model": YAML_MODEL, "thinking": thinking}]

        saved = client.put(SETTINGS_URL, json=KEEP_POLICY_BODY | {"roles": shown.json()["roles"]})

    assert saved.status_code == 200, saved.text
    assert saved.json()["override"] == "none"


def test_put_refuses_an_unknown_thinking_value(pipeline, provider):
    roles = [{"role": "translation", "model": YAML_MODEL, "thinking": "a lot"}]
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.put(SETTINGS_URL, json=KEEP_POLICY_BODY | {"roles": roles})

    assert response.status_code == 422, response.text
    assert "thinking" in response.text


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


@pytest.mark.parametrize(
    "content",
    [
        pytest.param('{"openai": "fake-secret-tail-12345"}', id="wrong-shape"),
        pytest.param('{"providers": {"openai": {"key": "fake-secret-tail-12345"', id="cut-off"),
    ],
)
def test_a_broken_key_file_never_shows_a_key_at_startup(pipeline, tmp_path, content):
    settings = tmp_path / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    (settings / "api-keys.json").write_text(content, encoding="utf-8")

    with pytest.raises(Exception) as raised:
        with TestClient(app):
            pass

    formatted = "".join(traceback.format_exception(raised.value))
    assert "fake-secret-tail-12345" not in formatted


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
        SAVE_BODY | {"providers": [{"name": "openai", "base_url": None, "api_key": REFUSED_KEY}]},
        ("providers.openai",),
        id="refused-key-alone",
    ),
    pytest.param(
        SAVE_BODY | {"providers": [{"name": "openai", "base_url": None, "api_key": ""}]},
        ("api_key",),
        id="empty-key",
    ),
    *(
        pytest.param(
            SAVE_BODY | {"providers": [{"name": "openai", "base_url": base_url, "api_key": SAVED_KEY}]},
            ("base_url",),
            id=f"base-url-{name}",
        )
        for name, base_url in INVALID_BASE_URLS.items()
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


@pytest.mark.parametrize("price", ["NaN", "Infinity", "1e400"])
def test_put_refuses_a_price_that_is_not_finite(validation_pipeline, provider, tmp_path, price):
    prices = {SAVED_MODEL: {"input_price": 0, "output_price": 2.0}}
    content = json.dumps(SAVE_BODY | {"prices": prices}).replace('"input_price": 0', f'"input_price": {price}')
    with TestClient(app, raise_server_exceptions=False) as client:
        baseline = save_baseline(client, tmp_path)
        response = client.put(SETTINGS_URL, content=content, headers={"content-type": "application/json"})

        assert response.status_code == 422, response.text
        assert SAVED_MODEL in response.text
        assert_nothing_changed(client, provider, tmp_path, baseline)


@pytest.mark.parametrize(
    "host", [UNREACHABLE_HOST, WEB_PAGE_HOST, INVALID_JSON_HOST], ids=["unreachable", "web-page", "invalid-json"]
)
def test_put_returns_502_when_the_provider_gives_no_model(validation_pipeline, provider, tmp_path, host):
    body = SAVE_BODY | {
        "providers": [{"name": "openai", "base_url": f"https://{host}/v1", "api_key": SAVED_KEY}],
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


def test_put_is_refused_while_a_run_is_starting(validation_pipeline, provider, tmp_path):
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

        started = {}

        def start_run():
            started["response"] = client.post(
                RUNS_URL,
                json={
                    "run_id": "starting-run",
                    "selection_id": selection.json()["selection_id"],
                    "mode": "dry_run",
                    "processing_size": 1,
                    "auto_repair": False,
                },
            )

        thread = threading.Thread(target=start_run)
        lock = app.state.datasets.store.lock(exclusive=True)
        lock.__enter__()
        try:
            thread.start()
            lock_file = tmp_path / "api-runs" / "starting-run.lock"
            deadline = time.monotonic() + 5
            while not lock_file.exists():
                if time.monotonic() >= deadline:
                    pytest.fail("The run did not create its lock file")
                time.sleep(0.01)

            response = client.put(SETTINGS_URL, json=SAVE_TARGET_BODY)

            assert response.status_code == 409, response.text
            assert "starting-run" in response.text
            assert_saved_settings_unchanged(client, tmp_path, baseline)
        finally:
            lock.__exit__(None, None, None)
            thread.join(timeout=5)

        assert not thread.is_alive()
        assert started["response"].status_code == 200, started["response"].text
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            summary = client.get(f"{RUNS_URL}/starting-run").json()
            if summary["status"] != "running":
                break
            time.sleep(0.01)
        assert summary["status"] == "completed", summary
        assert_saved_settings_unchanged(client, tmp_path, baseline)


def send_in_thread(send):
    """Send one request in a thread. `answer` holds the response after the thread ends."""
    answer = {}
    thread = threading.Thread(target=lambda: answer.update(response=send()))
    thread.start()
    return thread, answer


def test_put_is_refused_when_a_run_starts_during_the_model_check(
    validation_pipeline, provider, provider_gate, tmp_path
):
    with TestClient(app, raise_server_exceptions=False) as client:
        baseline = save_baseline(client, tmp_path, SAVE_BOTH_BODY)
        provider_gate.paused_check = TARGET_MODEL.removeprefix("openai:")
        saving, saved = send_in_thread(lambda: client.put(SETTINGS_URL, json=SAVE_TARGET_BODY))
        assert provider_gate.check_entered.wait(5)
        provider_gate.pause = True
        running, finished = send_in_thread(lambda: start_dry_run(client, tmp_path, "late-run"))
        assert provider_gate.entered.wait(5)

        provider_gate.check_release.set()
        saving.join(5)

        assert saved["response"].status_code == 409, saved["response"].text
        assert "late-run" in saved["response"].text
        assert_saved_settings_unchanged(client, tmp_path, baseline)
        provider_gate.release.set()
        running.join(10)
        assert finished["response"]["status"] == "completed", finished


def test_a_second_put_waits_and_keeps_the_key_of_the_first(validation_pipeline, provider, provider_gate):
    key_body = SAVE_BOTH_BODY | {"providers": SAVE_KEY_BODY["providers"]}
    with TestClient(app, raise_server_exceptions=False) as client:
        provider_gate.paused_check = SAVED_MODEL.removeprefix("openai:")
        first, first_answer = send_in_thread(lambda: client.put(SETTINGS_URL, json=key_body))
        assert provider_gate.check_entered.wait(5)
        second, second_answer = send_in_thread(lambda: client.put(SETTINGS_URL, json=SAVE_TARGET_BODY))
        second.join(0.3)
        assert second.is_alive()

        provider_gate.check_release.set()
        first.join(5)
        second.join(5)

        assert first_answer["response"].status_code == 200, first_answer["response"].text
        assert second_answer["response"].status_code == 200, second_answer["response"].text
        settings = client.get(SETTINGS_URL).json()
    assert settings["roles"][0]["model"] == TARGET_MODEL
    assert settings["providers"][0]["key_source"] == "saved"


def test_a_translation_that_runs_during_a_put_finishes_with_the_old_model(validation_pipeline, provider, provider_gate):
    with TestClient(app, raise_server_exceptions=False) as client:
        provider_gate.pause = True
        translating, answer = send_in_thread(
            lambda: client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a", "b"]})
        )
        assert provider_gate.entered.wait(5)

        saved = client.put(SETTINGS_URL, json=SAVE_BOTH_BODY)

        assert saved.status_code == 200, saved.text
        provider_gate.release.set()
        translating.join(5)
        assert answer["response"].status_code == 200, answer["response"].text
    # The second request goes out after the save, so the old client is still open.
    assert [request["model"] for request in model_requests(provider)] == ["gpt-6-luna", "gpt-6-luna"]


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


def test_put_changing_a_model_with_an_active_policy_asks_to_confirm(policy_pipeline, provider, tmp_path):
    locked_before = policy_pipeline.read_bytes()
    with TestClient(app, raise_server_exceptions=False) as client:
        before = client.get(SETTINGS_URL)
        assert before.status_code == 200, before.text
        assert before.json()["active_policy_version"] == POLICY_VERSION
        status = client.get(PIPELINE_CONFIG_URL)
        assert status.status_code == 200, status.text
        assert status.json()["active_policy_version"] == POLICY_VERSION
        assert status.json()["capabilities"]["production"] is True

        response = client.put(SETTINGS_URL, json=SAVE_BOTH_BODY)

        assert response.status_code == 409, response.text
        detail = response.json()["detail"].lower()
        assert "production" in detail
        assert "turns off" in detail
        assert client.get(SETTINGS_URL).json() == before.json()
        assert not (tmp_path / "settings" / "models.json").exists()
        after_status = client.get(PIPELINE_CONFIG_URL).json()
        assert after_status["active_policy_version"] == POLICY_VERSION
        assert after_status["capabilities"]["production"] is True
        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text
        assert [request["model"] for request in model_requests(provider)] == [YAML_MODEL.removeprefix("openai:")]
    assert policy_pipeline.read_bytes() == locked_before


def test_put_changing_a_model_with_confirmation_turns_production_off_after_a_restart(policy_pipeline, provider):
    locked_before = policy_pipeline.read_bytes()
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json=SAVE_BOTH_BODY_CONFIRMED)

        assert response.status_code == 200, response.text
        assert response.json()["active_policy_version"] is None
        assert response.json()["override"] == "active"
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["active_policy_version"] is None
        assert status["capabilities"]["production"] is False

    assert policy_pipeline.read_bytes() == locked_before

    with TestClient(app) as client:
        read = client.get(SETTINGS_URL)
        assert read.status_code == 200, read.text
        assert read.json()["active_policy_version"] is None
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["active_policy_version"] is None
        assert status["capabilities"]["production"] is False


@pytest.mark.parametrize(
    ("body", "expected_key_source"),
    [
        pytest.param(KEEP_POLICY_BODY, "environment", id="nothing-changed"),
        pytest.param(KEEP_POLICY_KEY_BODY, "saved", id="key-only"),
        pytest.param(KEEP_POLICY_PRICE_BODY, "environment", id="price-only"),
    ],
)
def test_a_put_without_a_model_change_keeps_the_policy(policy_pipeline, provider, body, expected_key_source):
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json=body)

        assert response.status_code == 200, response.text
        assert response.json()["active_policy_version"] == POLICY_VERSION
        assert response.json()["override"] == "none"
        assert response.json()["providers"][0]["key_source"] == expected_key_source
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["active_policy_version"] == POLICY_VERSION
        assert status["capabilities"]["production"] is True

    with TestClient(app) as client:
        read = client.get(SETTINGS_URL)
        assert read.status_code == 200, read.text
        assert read.json()["active_policy_version"] == POLICY_VERSION
        assert read.json()["providers"][0]["key_source"] == expected_key_source
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["active_policy_version"] == POLICY_VERSION
        assert status["capabilities"]["production"] is True


def test_a_key_save_never_turns_on_a_policy_that_was_off_at_startup(policy_pipeline, provider):
    locked = policy_pipeline.read_bytes()
    edit_translation_prompt(policy_pipeline)
    with TestClient(app) as client:
        assert client.get(SETTINGS_URL).json()["active_policy_version"] is None
        # The API still runs with the edited prompt that no final test approved.
        policy_pipeline.write_bytes(locked)

        response = client.put(SETTINGS_URL, json=KEEP_POLICY_KEY_BODY)

        assert response.status_code == 200, response.text
        assert response.json()["active_policy_version"] is None
        assert client.get(PIPELINE_CONFIG_URL).json()["capabilities"]["production"] is False


@pytest.mark.parametrize(
    "change_file",
    [
        pytest.param(lambda path: path.write_bytes(path.read_bytes() + b"# note\n"), id="edited"),
        pytest.param(lambda path: path.unlink(), id="deleted"),
    ],
)
def test_a_key_save_keeps_the_policy_when_the_locked_file_changes(policy_pipeline, provider, change_file):
    with TestClient(app, raise_server_exceptions=False) as client:
        change_file(policy_pipeline)

        response = client.put(SETTINGS_URL, json=KEEP_POLICY_KEY_BODY)

        assert response.status_code == 200, response.text
        assert response.json()["active_policy_version"] == POLICY_VERSION


def test_a_put_with_the_yaml_values_gives_the_policy_back(policy_pipeline, provider):
    with TestClient(app) as client:
        lost = client.put(SETTINGS_URL, json=SAVE_BOTH_BODY_CONFIRMED)
        assert lost.status_code == 200, lost.text
        assert lost.json()["active_policy_version"] is None

        restored = client.put(SETTINGS_URL, json=KEEP_POLICY_BODY)

        assert restored.status_code == 200, restored.text
        assert restored.json()["active_policy_version"] == POLICY_VERSION
        assert restored.json()["override"] == "none"
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["active_policy_version"] == POLICY_VERSION
        assert status["capabilities"]["production"] is True

    with TestClient(app) as client:
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["active_policy_version"] == POLICY_VERSION
        assert status["capabilities"]["production"] is True


def edit_yaml(config_path, change):
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    change(config)
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")


def edit_models_section(config_path):
    edit_yaml(config_path, lambda config: config["models"]["translation"].update({"model": JUDGE_MODEL}))


def edit_providers_section(config_path):
    edit_yaml(config_path, lambda config: config["providers"]["openai"].update({"settings": {"openai_store": True}}))


def edit_translation_prompt(config_path):
    edit_yaml(config_path, lambda config: config["translation"].update({"prompt": "Translate carefully."}))


def add_yaml_comment(config_path):
    config_path.write_text(config_path.read_text(encoding="utf-8") + "\n# a comment\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("edit_yaml_file", "expected_roles"),
    [
        pytest.param(
            edit_models_section,
            [{"role": "translation", "model": JUDGE_MODEL, "thinking": "low"}],
            id="models",
        ),
        pytest.param(
            edit_providers_section,
            [{"role": "translation", "model": YAML_MODEL, "thinking": "low"}],
            id="providers",
        ),
    ],
)
def test_a_yaml_section_change_makes_the_save_stale_at_startup(pipeline, provider, edit_yaml_file, expected_roles):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_KEY_AND_PRICE_BODY)
        assert saved.status_code == 200, saved.text
    edit_yaml_file(pipeline)

    with TestClient(app) as client:
        response = client.get(SETTINGS_URL)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "providers": [{"name": "openai", "base_url": None, "key_source": "saved"}],
            "roles": expected_roles,
            "prices": {},
            "override": "stale",
            "active_policy_version": None,
        }
        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text

    assert [request["model"] for request in model_requests(provider)] == [
        expected_roles[0]["model"].removeprefix("openai:")
    ]
    assert sent_keys(provider) == [SAVED_KEY]


@pytest.mark.parametrize("edit_yaml_file", [edit_models_section, edit_providers_section], ids=["models", "providers"])
def test_the_next_put_replaces_a_stale_save(pipeline, provider, edit_yaml_file):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_KEY_AND_PRICE_BODY)
        assert saved.status_code == 200, saved.text
    edit_yaml_file(pipeline)

    with TestClient(app) as client:
        assert client.get(SETTINGS_URL).json()["override"] == "stale"
        response = client.put(SETTINGS_URL, json=SAVE_KEY_BODY)
        assert response.status_code == 200, response.text
        assert response.json()["override"] == "active"

    with TestClient(app) as client:
        response = client.get(SETTINGS_URL)
        assert response.status_code == 200, response.text
        assert response.json()["override"] == "active"
        assert response.json()["roles"] == [{"role": "translation", "model": SAVED_MODEL, "thinking": "high"}]


@pytest.mark.parametrize("edit_yaml_file", [edit_translation_prompt, add_yaml_comment], ids=["prompt", "comment"])
def test_a_yaml_edit_outside_providers_and_models_keeps_the_save(pipeline, provider, edit_yaml_file):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_KEY_AND_PRICE_BODY)
        assert saved.status_code == 200, saved.text
    edit_yaml_file(pipeline)

    with TestClient(app) as client:
        response = client.get(SETTINGS_URL)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "providers": [{"name": "openai", "base_url": None, "key_source": "saved"}],
            "roles": [{"role": "translation", "model": SAVED_MODEL, "thinking": "high"}],
            "prices": {SAVED_MODEL: {"input_price": 1.0, "output_price": 2.0}},
            "override": "active",
            "active_policy_version": None,
        }
        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text

    assert [request["model"] for request in model_requests(provider)] == ["gpt-6-sol"]
    assert sent_keys(provider) == [SAVED_KEY]


def test_check_lists_the_provider_models_sorted(pipeline, provider):
    with TestClient(app) as client:
        response = client.post(CHECK_URL, json=CHECK_NEW_BASE_URL_WITH_KEY_BODY)

    assert response.status_code == 200, response.text
    assert response.json() == {"models": SORTED_MODEL_IDS}
    assert len(provider) == 1
    assert provider[0]["url"] == f"{NEW_BASE_URL}/models"
    assert provider[0]["headers"]["authorization"] == f"Bearer {ENTERED_KEY}"


def test_check_saves_nothing(pipeline, provider, tmp_path):
    with TestClient(app) as client:
        before = client.get(SETTINGS_URL).json()
        checked = client.post(CHECK_URL, json=CHECK_NEW_BASE_URL_WITH_KEY_BODY)

        assert checked.status_code == 200, checked.text
        assert client.get(SETTINGS_URL).json() == before
        settings = tmp_path / "settings"
        assert not settings.exists() or list(settings.iterdir()) == []
        requests_before = len(provider)
        next_check = client.post(CHECK_URL, json=CHECK_NEW_BASE_URL_BODY)

        assert next_check.status_code == 422, next_check.text
        assert provider[requests_before:] == []


def test_check_without_a_key_uses_the_saved_key(pipeline, provider):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_KEY_BODY)
        assert saved.status_code == 200, saved.text
        requests_before = len(provider)
        response = client.post(CHECK_URL, json=CHECK_DEFAULT_BODY)

    assert response.status_code == 200, response.text
    assert response.json() == {"models": SORTED_MODEL_IDS}
    checks = provider[requests_before:]
    assert len(checks) == 1
    assert checks[0]["url"] == "https://api.openai.com/v1/models"
    assert checks[0]["headers"]["authorization"] == f"Bearer {SAVED_KEY}"


def test_check_with_another_base_url_and_no_key_is_refused(pipeline, provider):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_KEY_BODY)
        assert saved.status_code == 200, saved.text
        requests_before = len(provider)
        response = client.post(CHECK_URL, json=CHECK_NEW_BASE_URL_BODY)

    assert response.status_code == 422, response.text
    assert "providers.openai" in response.text
    assert provider[requests_before:] == []


def test_check_returns_422_when_the_provider_refuses_the_key(pipeline, provider):
    body = CHECK_NEW_BASE_URL_WITH_KEY_BODY | {"api_key": REFUSED_KEY}
    with TestClient(app) as client:
        response = client.post(CHECK_URL, json=body)

    assert response.status_code == 422, response.text
    assert "providers.openai" in response.text
    assert REFUSED_KEY not in response.text


@pytest.mark.parametrize(
    "host", [UNREACHABLE_HOST, WEB_PAGE_HOST, INVALID_JSON_HOST], ids=["unreachable", "web-page", "invalid-json"]
)
def test_check_returns_502_when_the_provider_gives_no_model_list(pipeline, provider, host):
    body = CHECK_NEW_BASE_URL_WITH_KEY_BODY | {"base_url": f"https://{host}/v1"}
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(CHECK_URL, json=body)

    assert response.status_code == 502, response.text
    assert "providers.openai" in response.text
    assert ENTERED_KEY not in response.text


@pytest.mark.parametrize(
    "host",
    [
        pytest.param("empty-model-list.example", id="empty-object"),
        pytest.param("null-model-list.example", id="null-data"),
        pytest.param("model-without-id.example", id="model-without-id"),
    ],
)
def test_check_returns_502_when_the_model_list_is_malformed(pipeline, provider, host):
    body = CHECK_NEW_BASE_URL_WITH_KEY_BODY | {"base_url": f"https://{host}/v1"}
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(CHECK_URL, json=body)

    assert response.status_code == 502, response.text
    assert response.json()["detail"].startswith("providers.openai:")
    assert ENTERED_KEY not in response.text
    assert "entered-key" not in response.text


@pytest.mark.parametrize("base_url", INVALID_BASE_URLS.values(), ids=INVALID_BASE_URLS)
def test_check_refuses_an_invalid_base_url(pipeline, provider, base_url):
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(CHECK_URL, json=CHECK_NEW_BASE_URL_WITH_KEY_BODY | {"base_url": base_url})

    assert response.status_code == 422, response.text
    assert "base_url" in response.text
    assert ENTERED_KEY not in response.text
    assert provider == []


def test_check_ignores_spaces_around_the_base_url(pipeline, provider):
    with TestClient(app) as client:
        response = client.post(CHECK_URL, json=CHECK_NEW_BASE_URL_WITH_KEY_BODY | {"base_url": f" {NEW_BASE_URL} "})

    assert response.status_code == 200, response.text
    assert [request["url"] for request in provider] == [f"{NEW_BASE_URL}/models"]


def test_check_refuses_a_non_json_content_type(pipeline, provider):
    with TestClient(app) as client:
        response = client.post(
            CHECK_URL,
            content=json.dumps(CHECK_NEW_BASE_URL_WITH_KEY_BODY),
            headers={"Origin": "https://example.org", "Content-Type": "text/plain"},
        )

    assert response.status_code == 415, response.text
    assert provider == []


def start_dry_run(client, tmp_path, run_id):
    """Import the pair file, select both pairs and run a dry run to completion."""
    imported = client.post(
        "/api/v1/datasets/import",
        content=(tmp_path / "pairs.parquet").read_bytes(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert imported.status_code == 200, imported.text
    selection = client.post(
        "/api/v1/selections",
        json={"dataset_id": imported.json()["dataset_id"], "sample_size": 2, "seed": 1, "method": "random"},
    )
    assert selection.status_code == 200, selection.text
    started = client.post(
        RUNS_URL,
        json={
            "run_id": run_id,
            "selection_id": selection.json()["selection_id"],
            "mode": "dry_run",
            "processing_size": 1,
            "auto_repair": False,
        },
    )
    assert started.status_code == 200, started.text
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        summary = client.get(f"{RUNS_URL}/{run_id}").json()
        if summary["status"] != "running":
            return summary
        time.sleep(0.01)
    pytest.fail(f"Run {run_id} did not finish")


def usage_by_model(summary):
    return {total["model"]: total for total in summary["usage"]}


def test_a_saved_price_sets_the_cost_of_a_run(validation_pipeline, provider, provider_gate, tmp_path):
    provider_gate.usage = {"input_tokens": 1000, "output_tokens": 100}
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_TRANSLATION_PRICE_BODY)
        assert saved.status_code == 200, saved.text
        summary = start_dry_run(client, tmp_path, "saved-price-run")

    usage = usage_by_model(summary)
    # The fake provider reports 1000 input and 100 output tokens per call.
    # The dry run translates 2 pairs: 2000 input and 200 output tokens.
    # cost_usd = (2000 * 3.0 + 200 * 7.0) / 1_000_000 = 0.0074 USD.
    # A swapped price would give (2000 * 7.0 + 200 * 3.0) / 1_000_000 = 0.0146 USD.
    assert usage["gpt-6-luna"]["input_tokens"] == 2000
    assert usage["gpt-6-luna"]["output_tokens"] == 200
    assert usage["gpt-6-luna"]["cost_usd"] == pytest.approx(0.0074)


def test_a_model_without_a_price_has_no_cost(validation_pipeline, provider, provider_gate, tmp_path):
    provider_gate.usage = {"input_tokens": 1000, "output_tokens": 100}
    with TestClient(app) as client:
        summary = start_dry_run(client, tmp_path, "unpriced-run")

    assert summary["status"] == "completed"
    assert len(summary["usage"]) == 2
    assert all(total["cost_usd"] is None for total in summary["usage"])


def test_a_candidate_price_applies_without_a_saved_price(calibration_pipeline, provider, provider_gate, tmp_path):
    provider_gate.usage = {"input_tokens": 1000, "output_tokens": 100}
    with TestClient(app) as client:
        summary = start_dry_run(client, tmp_path, "candidate-price-run")

    usage = usage_by_model(summary)
    # The candidate price of gpt-6-luna is 5.0 input and 10.0 output USD per million tokens.
    # The dry run translates 2 pairs: cost_usd = (2000 * 5.0 + 200 * 10.0) / 1_000_000 = 0.012 USD.
    assert usage["gpt-6-luna"]["cost_usd"] == pytest.approx(0.012)


def test_a_saved_price_overrides_a_candidate_price(calibration_pipeline, provider, provider_gate, tmp_path):
    provider_gate.usage = {"input_tokens": 1000, "output_tokens": 100}
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_TRANSLATION_PRICE_BODY)
        assert saved.status_code == 200, saved.text
        summary = start_dry_run(client, tmp_path, "override-price-run")

    usage = usage_by_model(summary)
    # The saved price 3.0 / 7.0 wins over the candidate price 5.0 / 10.0:
    # cost_usd = (2000 * 3.0 + 200 * 7.0) / 1_000_000 = 0.0074 USD, not 0.012 USD.
    assert usage["gpt-6-luna"]["cost_usd"] == pytest.approx(0.0074)


def test_get_prices_shows_candidate_prices_and_saved_prices(calibration_pipeline, provider):
    with TestClient(app) as client:
        before = client.get(SETTINGS_URL)
        assert before.status_code == 200, before.text
        assert before.json()["prices"] == CANDIDATE_PRICES

        saved = client.put(SETTINGS_URL, json=SAVE_TRANSLATION_PRICE_BODY)
        assert saved.status_code == 200, saved.text
        expected = CANDIDATE_PRICES | SAVED_TRANSLATION_PRICE
        assert saved.json()["prices"] == expected
        after = client.get(SETTINGS_URL)
        assert after.status_code == 200, after.text
        assert after.json()["prices"] == expected


def test_saved_prices_survive_a_restart(calibration_pipeline, provider):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_TRANSLATION_PRICE_BODY)
        assert saved.status_code == 200, saved.text

    with TestClient(app) as client:
        response = client.get(SETTINGS_URL)
        assert response.status_code == 200, response.text
        assert response.json()["prices"] == CANDIDATE_PRICES | SAVED_TRANSLATION_PRICE


def test_a_candidate_price_sent_back_unchanged_follows_a_later_yaml_edit(calibration_pipeline, provider):
    """The console sends every price of GET back. Only an edited price is an override."""
    with TestClient(app) as client:
        shown = client.get(SETTINGS_URL).json()["prices"]
        saved = client.put(SETTINGS_URL, json=KEEP_POLICY_BODY | {"prices": shown | SAVED_TRANSLATION_PRICE})
        assert saved.status_code == 200, saved.text
        assert saved.json()["prices"] == CANDIDATE_PRICES | SAVED_TRANSLATION_PRICE
    new_price = {"input_price": 2.5, "output_price": 4.5}
    edit_yaml(
        calibration_pipeline,
        lambda config: [
            candidate.update(new_price)
            for candidate in config["calibration"]["judges"] + config["calibration"]["refinement_models"]["judges"]
            if candidate["model"] == JUDGE_MODEL
        ],
    )

    with TestClient(app) as client:
        prices = client.get(SETTINGS_URL).json()["prices"]

    assert prices == CANDIDATE_PRICES | SAVED_TRANSLATION_PRICE | {JUDGE_MODEL: new_price}


def test_an_open_calibration_run_resumes_after_a_price_save(calibration_pipeline, provider):
    with TestClient(app) as client:
        started = client.post(f"{CALIBRATION_URL}/refine", json={})
        assert started.status_code == 200, started.text
        sheet = started.json()["sheet"]
        assert started.json()["status"] == "waiting_for_grades"
        assert sheet is not None

        # The saved price is for the model of the candidate alpha.
        saved = client.put(SETTINGS_URL, json=SAVE_TRANSLATION_PRICE_BODY)
        assert saved.status_code == 200, saved.text

        grades = [{"item_id": item["item_id"], "has_error": False, "note": ""} for item in sheet["items"]]
        graded = client.put(f"{CALIBRATION_URL}/grades", json={"revision": sheet["revision"], "grades": grades})
        assert graded.status_code == 200, graded.text
        resumed = client.post(f"{CALIBRATION_URL}/refine", json={})

        assert resumed.status_code == 200, resumed.text


def test_calibration_command_uses_the_saved_key_without_the_env_key(calibration_pipeline, provider, monkeypatch):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_KEY_BODY)
        assert saved.status_code == 200, saved.text
    monkeypatch.setattr(app_config.openai, "api_key", None)
    requests_before = len(provider)

    calibration_commands.main(["refine", "--run-id", "run1"])

    requests = provider[requests_before:]
    assert requests
    assert all(request["url"].startswith("https://api.openai.com/v1") for request in requests)
    assert {request["headers"]["authorization"] for request in requests} == {f"Bearer {SAVED_KEY}"}
    assert (calibration_pipeline.parent / "calibration" / "run1" / "refine-round-1.csv").is_file()


def test_calibration_command_sends_the_saved_key_to_the_saved_base_url(calibration_pipeline, provider):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_NEW_BASE_URL_WITH_KEY_BODY)
        assert saved.status_code == 200, saved.text
    requests_before = len(provider)

    calibration_commands.main(["refine", "--run-id", "run1"])

    requests = provider[requests_before:]
    assert requests
    assert all(request["url"].startswith(NEW_BASE_URL) for request in requests)
    assert {request["headers"]["authorization"] for request in requests} == {f"Bearer {SAVED_KEY}"}


def test_calibration_command_falls_back_to_the_yaml_base_url_and_env_key_when_the_save_is_stale(
    calibration_pipeline, provider
):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json=SAVE_NEW_BASE_URL_WITH_KEY_BODY)
        assert saved.status_code == 200, saved.text
    requests_before = len(provider)

    calibration_commands.main(["refine", "--run-id", "run1"])

    fresh = provider[requests_before:]
    assert fresh
    assert all(request["url"].startswith(NEW_BASE_URL) for request in fresh)
    assert {request["headers"]["authorization"] for request in fresh} == {f"Bearer {SAVED_KEY}"}

    edit_models_section(calibration_pipeline)
    requests_before = len(provider)

    calibration_commands.main(["refine", "--run-id", "run2"])

    stale = provider[requests_before:]
    assert stale
    assert all(request["url"].startswith("https://api.openai.com/v1") for request in stale)
    assert {request["headers"]["authorization"] for request in stale} == {f"Bearer {FAKE_KEY}"}
