from fastapi.testclient import TestClient

from src.main import app


def test_lifespan_loads_pipeline_config_and_health_answers():
    with TestClient(app) as client:
        response = client.get("/health")

        assert response.json() == {"status": "ok"}
        assert client.app.state.pipeline_config.question_table is not None
        assert client.app.state.models == {}
