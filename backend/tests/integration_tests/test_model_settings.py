"""Model settings on the console through HTTP, with a fake OpenAI provider at its HTTP boundary."""

import asyncio
import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import duckdb
import httpx2
import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.app_config import app_config, load_pipeline_config
from src.calibration import __main__ as calibration_commands
from src.main import app
from src.runs.policy import hash_json

SETTINGS_URL = "/api/v1/settings/models"
TRANSLATION_URL = "/api/v1/translation"
RUNS_URL = "/api/v1/runs"
PIPELINE_CONFIG_URL = "/api/v1/pipeline/config"
YAML_MODEL = "openai:gpt-6-luna"
JUDGE_MODEL = "openai:gpt-5.5"
FAKE_KEY = "fake-test-key"
BATCH = {"run_id": "run1", "batch_id": "pilot"}
POLICY_VERSION = "locked"
PILOT_RUN_ID = "pilot"

# The model options of the YAML file. The key is the name the console shows.
MODEL_OPTIONS = {
    "gpt-6-luna": {"model": YAML_MODEL, "settings": {"thinking": "low"}},
    "gpt-6-sol": {"model": "openai:gpt-6-sol", "settings": {"thinking": "high"}},
    "gpt-5.5": {"model": JUDGE_MODEL, "settings": {"thinking": "low"}},
    "bad-settings": {"model": "openai:gpt-6-sol", "settings": {"unknown_setting": "value"}},
}


def write_pipeline(tmp_path, monkeypatch, config, config_path=None):
    config_path = config_path or tmp_path / "config.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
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


def base_config(model_options=None):
    """The sections every pipeline needs, with model options the console offers."""
    return {
        "app": {"data_dir": "."},
        "providers": {"openai": {"base_url": None, "settings": {"openai_store": False}}},
        "models": {
            "translation": {"model": YAML_MODEL, "settings": {"thinking": "low"}},
            "judge_a": {"model": JUDGE_MODEL, "settings": {"thinking": "low"}},
        },
        "model_options": MODEL_OPTIONS if model_options is None else model_options,
        "glossary": {"path": "names.csv", "version": "v1"},
        "translation": {"source": "pairs.parquet", "policy_version": POLICY_VERSION, "prompt": "Translate."},
        "translation_rules": {"english_words": ["leaf"]},
        "validation": {"judge_roles": ["judge_a"], "policy_version": POLICY_VERSION, "judge_prompt": "Judge."},
    }


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    """A YAML file with model options, a translation model, a judge role, and translation inputs."""
    return write_pipeline(tmp_path, monkeypatch, base_config())


@pytest.fixture
def incomplete_panel_pipeline(tmp_path, monkeypatch):
    """A YAML file where judge_b has no model, so the judge panel is incomplete."""
    config = base_config()
    config["validation"]["judge_roles"] = ["judge_a", "judge_b"]
    return write_pipeline(tmp_path, monkeypatch, config)


@pytest.fixture
def no_key_pipeline(tmp_path, monkeypatch):
    """A YAML file with no models, so the API starts without an environment key."""
    config = base_config()
    config["models"] = {}
    config.pop("validation")
    config.pop("translation_rules")
    config_path = write_pipeline(tmp_path, monkeypatch, config)
    monkeypatch.setattr(app_config.openai, "api_key", None)
    return config_path


@pytest.fixture
def provider_gate():
    """Pause a model answer, and set the token counts of an answer."""
    gate = SimpleNamespace(
        pause=False,
        entered=threading.Event(),
        release=threading.Event(),
        usage={"input_tokens": 1, "output_tokens": 1},
    )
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


def sent_keys(provider):
    return [
        request["headers"]["authorization"].removeprefix("Bearer ")
        for request in provider
        if request["url"].endswith("/responses")
    ]


def test_get_lists_the_option_names_in_yaml_order_and_the_roles_in_contract_order(pipeline, provider):
    with TestClient(app) as client:
        response = client.get(SETTINGS_URL)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "options": ["gpt-6-luna", "gpt-6-sol", "gpt-5.5", "bad-settings"],
        "roles": [
            {"role": "translation", "choice": None, "yaml_model": YAML_MODEL},
            {"role": "judge_a", "choice": None, "yaml_model": JUDGE_MODEL},
        ],
    }


def test_get_shows_a_saved_choice_and_a_role_without_a_yaml_model(pipeline, provider):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol"}})
        assert saved.status_code == 200, saved.text

    edit_yaml(pipeline, lambda config: config["models"].pop("judge_a"))

    with TestClient(app) as client:
        response = client.get(SETTINGS_URL)

    assert response.status_code == 200, response.text
    assert response.json()["roles"] == [
        {"role": "translation", "choice": "gpt-6-sol", "yaml_model": YAML_MODEL},
        {"role": "judge_a", "choice": None, "yaml_model": None},
    ]


def test_put_changes_the_translation_model_of_the_next_request_without_a_restart(pipeline, provider):
    yaml_before = pipeline.read_bytes()
    with TestClient(app) as client:
        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text
        assert [request["model"] for request in model_requests(provider)] == ["gpt-6-luna"]

        response = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol"}})

        assert response.status_code == 200, response.text
        assert response.json()["roles"][0]["choice"] == "gpt-6-sol"

        translated = client.post(TRANSLATION_URL, json=BATCH | {"run_id": "run2", "pair_ids": ["b"]})
        assert translated.status_code == 200, translated.text
        requests = model_requests(provider)
        assert [request["model"] for request in requests] == ["gpt-6-luna", "gpt-6-sol"]
        # The option carries its own settings: thinking high, not the YAML low.
        assert requests[-1]["reasoning"]["effort"] == "high"

    assert pipeline.read_bytes() == yaml_before


def test_a_choice_survives_a_restart(pipeline, provider):
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol"}})
        assert response.status_code == 200, response.text

    with TestClient(app) as client:
        response = client.get(SETTINGS_URL)
        assert response.status_code == 200, response.text
        assert response.json()["roles"][0]["choice"] == "gpt-6-sol"
        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text
        assert [request["model"] for request in model_requests(provider)] == ["gpt-6-sol"]


def test_null_and_an_omitted_role_return_the_role_to_the_yaml_model(pipeline, provider):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol", "judge_a": "gpt-5.5"}})
        assert saved.status_code == 200, saved.text

        # null returns translation to the YAML model; the omitted judge_a is the same as null.
        response = client.put(SETTINGS_URL, json={"choices": {"translation": None}})

        assert response.status_code == 200, response.text
        assert response.json()["roles"] == [
            {"role": "translation", "choice": None, "yaml_model": YAML_MODEL},
            {"role": "judge_a", "choice": None, "yaml_model": JUDGE_MODEL},
        ]

        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text
        assert [request["model"] for request in model_requests(provider)] == ["gpt-6-luna"]


REFUSED_CHOICES = [
    pytest.param(
        {"choices": {"ghost": "gpt-6-sol"}},
        ("ghost",),
        id="unknown-role",
    ),
    pytest.param(
        {"choices": {"translation": "gpt-6-unknown"}},
        ("gpt-6-unknown",),
        id="unknown-option",
    ),
    pytest.param(
        {"choices": {"translation": "gpt-6-sol", "judge_a": "gpt-6-sol"}},
        ("judge_a",),
        id="judge-equals-translation",
    ),
    pytest.param(
        {"choices": {"translation": "bad-settings"}},
        ("unknown_setting",),
        id="setting-the-model-does-not-take",
    ),
]


@pytest.mark.parametrize(("body", "expected"), REFUSED_CHOICES)
def test_put_refuses_an_invalid_choice_and_changes_nothing(pipeline, provider, tmp_path, body, expected):
    with TestClient(app, raise_server_exceptions=False) as client:
        baseline = save_baseline(client, tmp_path)
        response = client.put(SETTINGS_URL, json=body)

        assert response.status_code == 422, response.text
        for token in expected:
            assert token in response.text
        assert_nothing_changed(client, provider, tmp_path, baseline)


def test_put_refuses_a_judge_equal_to_translation_with_an_incomplete_panel(
    incomplete_panel_pipeline, provider, tmp_path
):
    """An incomplete judge panel must not hide a judge that equals the translation."""
    with TestClient(app, raise_server_exceptions=False) as client:
        baseline = save_baseline(client, tmp_path)
        response = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol", "judge_a": "gpt-6-sol"}})

        assert response.status_code == 422, response.text
        assert "judge_a" in response.text
        assert client.get(SETTINGS_URL).json() == baseline["get"]
        choices_file = tmp_path / "settings" / "model-choices.json"
        current = choices_file.read_bytes() if choices_file.exists() else None
        assert current == baseline["file"]


def test_put_without_an_api_key_is_refused_and_changes_nothing(no_key_pipeline, provider, tmp_path):
    with TestClient(app, raise_server_exceptions=False) as client:
        before = client.get(SETTINGS_URL).json()
        response = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol"}})

        assert response.status_code == 422, response.text
        assert "OPENAI_API_KEY" in response.text
        assert client.get(SETTINGS_URL).json() == before
        assert not (tmp_path / "settings" / "model-choices.json").exists()
    assert provider == []


def save_baseline(client, tmp_path):
    """Save a known choice and record the file, the GET answer and the model in use."""
    response = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol"}})
    assert response.status_code == 200, response.text
    choices_file = tmp_path / "settings" / "model-choices.json"
    return {
        "get": client.get(SETTINGS_URL).json(),
        "file": choices_file.read_bytes() if choices_file.exists() else None,
    }


def assert_nothing_changed(client, provider, tmp_path, baseline):
    assert client.get(SETTINGS_URL).json() == baseline["get"]
    choices_file = tmp_path / "settings" / "model-choices.json"
    current = choices_file.read_bytes() if choices_file.exists() else None
    assert current == baseline["file"]
    translated = client.post(TRANSLATION_URL, json=BATCH | {"run_id": "after-refusal", "pair_ids": ["a"]})
    assert translated.status_code == 200, translated.text
    assert model_requests(provider)[-1]["model"] == "gpt-6-sol"


def import_and_select(client, tmp_path):
    """Import the pair file and select both pairs. Return the selection id."""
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
    return selection.json()["selection_id"]


def start_dry_run(client, tmp_path, run_id):
    """Import the pair file, select both pairs and start a dry run."""
    selection_id = import_and_select(client, tmp_path)
    started = client.post(
        RUNS_URL,
        json={
            "run_id": run_id,
            "selection_id": selection_id,
            "mode": "dry_run",
            "processing_size": 1,
            "auto_repair": False,
        },
    )
    assert started.status_code == 200, started.text


def wait_for_run(client, run_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        summary = client.get(f"{RUNS_URL}/{run_id}").json()
        if summary["status"] != "running":
            return summary
        time.sleep(0.01)
    pytest.fail(f"Run {run_id} did not finish")


def test_put_is_refused_with_409_while_a_run_is_active(pipeline, provider, provider_gate, tmp_path):
    with TestClient(app, raise_server_exceptions=False) as client:
        baseline = save_baseline(client, tmp_path)
        provider_gate.pause = True
        start_dry_run(client, tmp_path, "active-run")
        assert provider_gate.entered.wait(5)

        response = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-luna"}})

        assert response.status_code == 409, response.text
        assert "active-run" in response.text
        assert client.get(SETTINGS_URL).json() == baseline["get"]

        provider_gate.pause = False
        provider_gate.release.set()
        summary = wait_for_run(client, "active-run")
        assert summary["status"] == "completed", summary


def test_put_is_refused_with_409_while_a_run_is_starting(pipeline, provider, tmp_path):
    with TestClient(app, raise_server_exceptions=False) as client:
        baseline = save_baseline(client, tmp_path)
        selection_id = import_and_select(client, tmp_path)

        started = {}

        def start_run():
            started["response"] = client.post(
                RUNS_URL,
                json={
                    "run_id": "starting-run",
                    "selection_id": selection_id,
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

            response = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-luna"}})

            assert response.status_code == 409, response.text
            assert "starting-run" in response.text
            assert client.get(SETTINGS_URL).json() == baseline["get"]
        finally:
            lock.__exit__(None, None, None)
            thread.join(timeout=5)

        assert not thread.is_alive()
        assert started["response"].status_code == 200, started["response"].text
        summary = wait_for_run(client, "starting-run")
        assert summary["status"] == "completed", summary


def send_in_thread(send):
    """Send one request in a thread. `answer` holds the response after the thread ends."""
    answer = {}
    thread = threading.Thread(target=lambda: answer.update(response=send()))
    thread.start()
    return thread, answer


def test_a_translation_in_progress_during_a_put_finishes_with_the_old_model(pipeline, provider, provider_gate):
    with TestClient(app, raise_server_exceptions=False) as client:
        provider_gate.pause = True
        translating, answer = send_in_thread(
            lambda: client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a", "b"]})
        )
        assert provider_gate.entered.wait(5)

        saved = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol"}})

        assert saved.status_code == 200, saved.text
        provider_gate.pause = False
        provider_gate.release.set()
        translating.join(5)
        assert answer["response"].status_code == 200, answer["response"].text

        # A new translation after the save uses the new model.
        translated = client.post(TRANSLATION_URL, json=BATCH | {"run_id": "run2", "pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text

    # The in-progress translation sent both requests with the old model. Its second request
    # went out after the save swapped the runtime, but the translation kept its own model.
    requests = model_requests(provider)
    assert [request["model"] for request in requests[:2]] == ["gpt-6-luna", "gpt-6-luna"]
    assert requests[2]["model"] == "gpt-6-sol"


def edit_yaml(config_path, change):
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    change(config)
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def remove_judge_role(config):
    """Replace judge_a with judge_b, so the saved choice of judge_a names a role that is gone."""
    config["models"]["judge_b"] = {"model": JUDGE_MODEL, "settings": {"thinking": "low"}}
    config["validation"]["judge_roles"] = ["judge_b"]


@pytest.mark.parametrize(
    ("saved_choices", "edit", "role", "role_still_listed"),
    [
        pytest.param(
            {"translation": "gpt-6-sol"},
            lambda config: config["model_options"].pop("gpt-6-sol"),
            "translation",
            True,
            id="option-gone",
        ),
        pytest.param(
            {"judge_a": "gpt-6-sol"},
            remove_judge_role,
            "judge_a",
            False,
            id="role-gone",
        ),
    ],
)
def test_a_saved_choice_whose_option_or_role_is_gone_is_skipped_at_startup(
    pipeline, provider, caplog, saved_choices, edit, role, role_still_listed
):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json={"choices": saved_choices})
        assert saved.status_code == 200, saved.text
    edit_yaml(pipeline, edit)

    with caplog.at_level(logging.WARNING):
        with TestClient(app) as client:
            response = client.get(SETTINGS_URL)
            assert response.status_code == 200, response.text
            roles = {entry["role"]: entry for entry in response.json()["roles"]}
            if role_still_listed:
                assert roles[role]["choice"] is None
            else:
                assert role not in roles
            translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
            assert translated.status_code == 200, translated.text

    assert role in caplog.text
    assert [request["model"] for request in model_requests(provider)] == ["gpt-6-luna"]


def full_config(tmp_path, calibration):
    """Every section that a run and a calibration need."""
    return {
        "app": {"data_dir": str(tmp_path)},
        "providers": {"openai": {"base_url": None, "settings": {"openai_store": False}}},
        "models": {
            "translation": {"model": YAML_MODEL, "settings": {"thinking": "low"}},
            "judge_a": {"model": JUDGE_MODEL, "settings": {"thinking": "low"}},
        },
        "model_options": MODEL_OPTIONS,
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


def candidate(name):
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


def test_a_put_with_another_model_turns_production_off_and_a_put_back_on(policy_pipeline, provider):
    with TestClient(app) as client:
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["capabilities"]["production"] is True

        # An option whose model differs from the YAML model turns production off.
        response = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol"}})
        assert response.status_code == 200, response.text
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["capabilities"]["production"] is False

    # After a restart, production stays off.
    with TestClient(app) as client:
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["capabilities"]["production"] is False

        # An option equal to the YAML model keeps production on.
        response = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-luna"}})
        assert response.status_code == 200, response.text
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["capabilities"]["production"] is True

    with TestClient(app) as client:
        status = client.get(PIPELINE_CONFIG_URL).json()
        assert status["capabilities"]["production"] is True


def test_a_put_asks_the_provider_nothing(pipeline, provider):
    with TestClient(app) as client:
        response = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol"}})
        assert response.status_code == 200, response.text

    assert provider == []


def test_a_leftover_models_json_and_api_keys_json_change_nothing(pipeline, provider, tmp_path):
    """Files of the previous version are neither read nor deleted."""
    settings = tmp_path / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    (settings / "models.json").write_text(
        json.dumps({"providers": {}, "roles": {}, "prices": {}, "yaml_sha256": "old"}), encoding="utf-8"
    )
    (settings / "api-keys.json").write_text(
        json.dumps({"providers": {"openai": {"key": "old-saved-key", "base_url": None}}}), encoding="utf-8"
    )

    with TestClient(app) as client:
        response = client.get(SETTINGS_URL)
        assert response.status_code == 200, response.text
        assert response.json()["roles"][0]["choice"] is None
        translated = client.post(TRANSLATION_URL, json=BATCH | {"pair_ids": ["a"]})
        assert translated.status_code == 200, translated.text

    assert sent_keys(provider) == [FAKE_KEY]
    assert (settings / "models.json").exists()
    assert (settings / "api-keys.json").exists()


def test_dry_run_reason_names_the_missing_config_sections(pipeline, provider, tmp_path, monkeypatch):
    """The config response names the sections that block dry run, so the console can say what to fix."""
    with TestClient(app) as client:
        caps = client.get(PIPELINE_CONFIG_URL).json()["capabilities"]
        assert caps["dry_run"] is True
        assert caps["dry_run_reason"] is None

    # Remove the validation section and the translation rules. Dry run needs both.
    config = base_config()
    config.pop("validation")
    config.pop("translation_rules")
    write_pipeline(tmp_path, monkeypatch, config)

    with TestClient(app) as client:
        caps = client.get(PIPELINE_CONFIG_URL).json()["capabilities"]
        assert caps["dry_run"] is False
        assert caps["dry_run_reason"] is not None
        assert "validation" in caps["dry_run_reason"]
        assert "translation_rules" in caps["dry_run_reason"]


PRICED_CANDIDATES = {
    "alpha": (YAML_MODEL, 5.0, 10.0),
    "beta": (JUDGE_MODEL, 2.0, 4.0),
    "gamma": ("openai:gamma", 6.0, 12.0),
    "delta": ("openai:delta", 8.0, 16.0),
    "luna": ("openai:luna", 9.0, 18.0),
}


def priced_candidate(name):
    model, input_price, output_price = PRICED_CANDIDATES[name]
    return {"name": name, "model": model, "input_price": input_price, "output_price": output_price}


def priced_calibration():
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
def priced_pipeline(tmp_path, monkeypatch):
    """A YAML file with prices, model options, and the 2 pairs of write_pipeline."""
    config = full_config(tmp_path, priced_calibration())
    config["prices"] = {"openai:gpt-6-sol": {"input_price": 3.0, "output_price": 7.0}}
    return write_pipeline(tmp_path, monkeypatch, config)


@pytest.fixture
def calibration_pipeline(tmp_path, monkeypatch):
    """A YAML file with calibration candidates, prices, and 12 grouped pairs for the calibration command."""
    config = full_config(tmp_path, priced_calibration())
    config["prices"] = {"openai:gpt-6-sol": {"input_price": 3.0, "output_price": 7.0}}
    config_path = write_pipeline(tmp_path, monkeypatch, config)
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT 'p' || id AS qa_id, 'img' || id AS image_id, 'leaf' || id AS split_group_id, 'val' AS split,
                   'diagnosis' AS question_category, 'What ' || id AS question, 'Red leaf spot' AS answer,
                   'tea' AS crop, 'red leaf spot' AS disease, 'disease' AS category, 'UNKNOWN' AS severity
            FROM (VALUES (1), (2), (3), (4), (5), (6), (7), (8), (9), (10), (11), (12)) pairs(id)
        """).write_parquet(str(tmp_path / "pairs.parquet"))
    return config_path


def usage_by_model(summary):
    return {total["model"]: total for total in summary["usage"]}


def test_a_price_from_the_yaml_prices_section_sets_the_cost_of_a_run_with_a_chosen_model(
    priced_pipeline, provider, provider_gate, tmp_path
):
    provider_gate.usage = {"input_tokens": 1000, "output_tokens": 100}
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol"}})
        assert saved.status_code == 200, saved.text
        start_dry_run(client, tmp_path, "priced-run")
        summary = wait_for_run(client, "priced-run")

    usage = usage_by_model(summary)
    # The YAML prices section sets 3.0 input and 7.0 output USD per million tokens for gpt-6-sol.
    # The dry run translates 2 pairs: 2000 input and 200 output tokens.
    # cost_usd = (2000 * 3.0 + 200 * 7.0) / 1_000_000 = 0.0074 USD.
    assert usage["gpt-6-sol"]["cost_usd"] == pytest.approx(0.0074)


def test_a_model_without_a_price_has_no_cost(pipeline, provider, provider_gate, tmp_path):
    provider_gate.usage = {"input_tokens": 1000, "output_tokens": 100}
    with TestClient(app) as client:
        start_dry_run(client, tmp_path, "unpriced-run")
        summary = wait_for_run(client, "unpriced-run")

    assert summary["status"] == "completed"
    assert summary["usage"], "The run must report usage for the assertion below to mean anything."
    assert all(total["cost_usd"] is None for total in summary["usage"])


def test_a_calibration_candidate_price_applies_without_an_entry_in_prices(
    priced_pipeline, provider, provider_gate, tmp_path
):
    provider_gate.usage = {"input_tokens": 1000, "output_tokens": 100}
    with TestClient(app) as client:
        start_dry_run(client, tmp_path, "candidate-price-run")
        summary = wait_for_run(client, "candidate-price-run")

    usage = usage_by_model(summary)
    # The candidate price of gpt-6-luna is 5.0 input and 10.0 output USD per million tokens.
    # cost_usd = (2000 * 5.0 + 200 * 10.0) / 1_000_000 = 0.012 USD.
    assert usage["gpt-6-luna"]["cost_usd"] == pytest.approx(0.012)


def test_the_calibration_command_uses_the_environment_key_and_ignores_a_saved_choice(calibration_pipeline, provider):
    with TestClient(app) as client:
        saved = client.put(SETTINGS_URL, json={"choices": {"translation": "gpt-6-sol"}})
        assert saved.status_code == 200, saved.text
    requests_before = len(provider)

    calibration_commands.main(["refine", "--run-id", "run1"])

    requests = provider[requests_before:]
    assert requests
    assert all(request["url"].startswith("https://api.openai.com/v1") for request in requests)
    assert {request["headers"]["authorization"] for request in requests} == {f"Bearer {FAKE_KEY}"}


def test_the_calibration_command_ends_with_one_line_when_the_key_is_missing(
    calibration_pipeline, provider, monkeypatch, capsys
):
    monkeypatch.setattr(app_config.openai, "api_key", None)

    with pytest.raises(SystemExit) as raised:
        calibration_commands.main(["refine", "--run-id", "run1"])

    assert str(raised.value) == "providers.openai: OPENAI_API_KEY is not set."
    output = capsys.readouterr()
    assert "Traceback" not in output.err


def test_the_shipped_default_yaml_offers_the_contract_model_options():
    """The shipped config lists the options the contract names, in order, each with thinking low."""
    config = load_pipeline_config(Path("configs/default.yaml"))
    assert list(config.model_options) == ["gpt-6-luna", "gpt-5.6-luna"]
    assert all(option.settings == {"thinking": "low"} for option in config.model_options.values())
