import httpx
import openai
import pytest
import yaml
from fastapi.testclient import TestClient
from openai.resources import AsyncModels
from openai.types import Model
from pydantic import SecretStr

from src.app_config import app_config
from src.main import app


@pytest.fixture
def write_config(tmp_path, monkeypatch):
    path = tmp_path / "pipeline.yaml"
    monkeypatch.setattr(app_config.pipeline, "config_path", path)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
    return lambda text: path.write_text(text, encoding="utf-8")


def test_roles_share_a_client_that_is_closed_at_shutdown(write_config):
    write_config(
        "{providers: {openai: {}}, models: {translation: {model: openai:model-a}, judge: {model: openai:model-b}}}"
    )

    with TestClient(app) as client:
        models = client.app.state.runtimes.current.models
        openai_client = client.app.state.runtimes.current.providers["openai"].client

        assert {role: model.model_name for role, model in models.items()} == {
            "translation": "model-a",
            "judge": "model-b",
        }
        assert models["translation"].client is models["judge"].client is openai_client
        assert not openai_client.is_closed()

    assert openai_client.is_closed()


@pytest.mark.parametrize(
    "role_config",
    [
        pytest.param({"model": "model-a"}, id="malformed_name"),
        pytest.param({"model": "openai:model-a", "temperature": 0}, id="unknown_field"),
        pytest.param({"model": "openai:model-a", "settings": {"thinkng": "low"}}, id="unknown_setting"),
        pytest.param({"settings": {"thinking": "low"}}, id="missing_model"),
        pytest.param("openai:model-a", id="role_is_not_a_mapping"),
        pytest.param(None, id="role_is_null"),
    ],
)
def test_invalid_role_stops_startup_and_is_named(write_config, role_config):
    roles = {"translation": {"model": "openai:model-a"}, "judge": role_config}
    write_config(yaml.safe_dump({"providers": {"openai": {}}, "models": roles}))

    with pytest.raises(ValueError, match=r"models\.judge"), TestClient(app):
        pass


@pytest.mark.parametrize("config_text", ["models: []", "models: [openai:model-a]", "models: openai:model-a"])
def test_models_that_is_not_a_mapping_stops_startup(write_config, config_text):
    write_config(config_text)

    with pytest.raises(ValueError, match="models"), TestClient(app):
        pass


@pytest.mark.parametrize("config_text", ["{}", "", "models: null", "models: {}"])
def test_app_without_configured_models_starts(write_config, config_text):
    write_config(config_text)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.app.state.runtimes.current.models == {}


def test_used_provider_without_an_api_key_stops_startup(write_config, monkeypatch):
    monkeypatch.setattr(app_config.openai, "api_key", None)
    write_config("{providers: {openai: {}}, models: {translation: {model: openai:model-a}}}")

    with pytest.raises(ValueError, match=r"providers\.openai: OPENAI_API_KEY"), TestClient(app):
        pass


def test_model_check_reports_each_model_once(write_config, monkeypatch):
    async def retrieve(self, model):
        request = httpx.Request("GET", "https://api.openai.com/v1/models/" + model)
        if model == "missing":
            raise openai.NotFoundError("Unknown model", response=httpx.Response(404, request=request), body=None)
        if model == "slow":
            raise openai.APITimeoutError(request)
        return Model(id=model, object="model", created=0, owned_by="openai")

    monkeypatch.setattr(AsyncModels, "retrieve", retrieve)
    names = {"translation": "ready", "judge_a": "ready", "judge_b": "missing", "judge_c": "slow"}
    roles = {role: {"model": f"openai:{name}"} for role, name in names.items()}
    write_config(yaml.safe_dump({"providers": {"openai": {}}, "models": roles}, sort_keys=False))

    with TestClient(app) as client:
        assert client.get("/api/v1/pipeline/models").json() == [
            {"model": "ready", "roles": ["translation", "judge_a"], "status": "available", "error": None},
            {"model": "missing", "roles": ["judge_b"], "status": "not_found", "error": None},
            {"model": "slow", "roles": ["judge_c"], "status": "unknown", "error": "APITimeoutError"},
        ]
