import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.app_config import app_config
from src.inference.llm import ModelSettings
from src.main import app


@pytest.fixture
def write_config(tmp_path, monkeypatch):
    path = tmp_path / "pipeline.yaml"
    monkeypatch.setattr(app_config.pipeline, "config_path", path)
    return lambda text: path.write_text(text, encoding="utf-8")


def test_restart_uses_the_model_now_in_the_config(write_config, demo_provider):
    write_config("models: {translation: {model: demo/model-a}}")
    with TestClient(app) as client:
        assert client.app.state.models["translation"].generate("Translate this") == "model-a response 1"

    write_config("models: {translation: {model: demo/model-b}}")
    with TestClient(app) as client:
        assert client.app.state.models["translation"].generate("Translate this") == "model-b response 1"


def test_each_role_gets_its_own_client_built_once(write_config, demo_provider):
    write_config(
        yaml.safe_dump(
            {
                "models": {
                    "translation": {"model": "demo/model-a", "effort": "low"},
                    "judge": {"model": "demo/model-b", "base_url": "http://localhost:9000"},
                }
            }
        )
    )

    with TestClient(app) as client:
        models = client.app.state.models

        assert models.keys() == {"translation", "judge"}
        assert models["translation"].generate("Translate this") == "model-a response 1"
        assert models["judge"].generate("Judge this") == "model-b response 1"
        assert client.app.state.models["translation"] is models["translation"]
        assert sorted(demo_provider.built, key=lambda built: built[0]) == [
            ("model-a", ModelSettings(model="demo/model-a", effort="low")),
            ("model-b", ModelSettings(model="demo/model-b", base_url="http://localhost:9000")),
        ]


@pytest.mark.parametrize(
    "role_config",
    [
        pytest.param({"model": "model-a"}, id="malformed_name"),
        pytest.param({"model": "unknown/model-a"}, id="unknown_provider"),
        pytest.param({"model": "demo/model-a", "temperature": "0"}, id="unknown_setting"),
        pytest.param({"model": "demo/model-a", "priority": "flex"}, id="setting_rejected_by_adapter"),
        pytest.param({"effort": "low"}, id="missing_model"),
        pytest.param("demo/model-a", id="role_is_not_a_mapping"),
        pytest.param(None, id="role_is_null"),
    ],
)
def test_invalid_role_stops_startup_and_is_named(write_config, demo_provider, role_config):
    write_config(yaml.safe_dump({"models": {"translation": {"model": "demo/model-a"}, "judge": role_config}}))

    with pytest.raises(ValueError, match=r"models\.judge"), TestClient(app):
        pass


@pytest.mark.parametrize("config_text", ["models: []", "models: [demo/model-a]", "models: demo/model-a"])
def test_models_that_is_not_a_mapping_stops_startup(write_config, config_text):
    write_config(config_text)

    with pytest.raises(ValueError, match="models"), TestClient(app):
        pass


@pytest.mark.parametrize("config_text", ["{}", "", "models: null", "models: {}"])
def test_app_without_configured_models_starts(write_config, config_text):
    write_config(config_text)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.app.state.models == {}


def test_openai_role_starts_with_an_api_key(write_config, monkeypatch):
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
    write_config("models: {translation: {model: openai/gpt-6-luna, effort: low}}")

    with TestClient(app) as client:
        assert client.app.state.models.keys() == {"translation"}


def test_openai_role_without_an_api_key_stops_startup(write_config, monkeypatch):
    monkeypatch.setattr(app_config.openai, "api_key", None)
    write_config("models: {translation: {model: openai/gpt-6-luna}}")

    with pytest.raises(ValueError, match=r"models\.translation: OPENAI_API_KEY"), TestClient(app):
        pass
