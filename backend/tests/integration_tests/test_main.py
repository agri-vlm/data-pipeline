from fastapi.testclient import TestClient

from src.app_config import app_config
from src.main import app


def test_default_config_starts_without_an_api_key_and_health_answers(monkeypatch):
    monkeypatch.setattr(app_config.openai, "api_key", None)

    with TestClient(app) as client:
        response = client.get("/health")

        assert response.json() == {"status": "ok"}
        assert client.app.state.pipeline_config.question_table is not None
        assert client.app.state.models == {}


def test_default_config_asks_openai_not_to_store_content():
    with TestClient(app) as client:
        assert client.app.state.pipeline_config.providers["openai"].settings["openai_store"] is False
