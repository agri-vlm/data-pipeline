import time
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from pydantic import SecretStr

from src.app_config import app_config
from src.main import app


def test_default_config_starts_without_an_api_key_and_health_answers(monkeypatch):
    monkeypatch.setattr(app_config.openai, "api_key", None)

    with TestClient(app) as client:
        response = client.get("/health")

        assert response.json() == {"status": "ok"}
        assert client.app.state.runtimes.current.config.question_table is not None
        assert client.app.state.runtimes.current.models == {}


def test_default_config_asks_openai_not_to_store_content():
    with TestClient(app) as client:
        assert client.app.state.runtimes.current.config.providers["openai"].settings["openai_store"] is False


def test_yaml_sets_api_title_at_startup(tmp_path, monkeypatch):
    path = tmp_path / "pipeline.yaml"
    path.write_text("app: {title: Pilot API}", encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", path)
    with TestClient(app) as client:
        assert client.get("/openapi.json").json()["info"]["title"] == "Pilot API"


def test_default_yaml_keeps_existing_run_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config.pipeline, "data_dir", tmp_path)
    with TestClient(app) as client:
        assert client.app.state.runtimes.current.config.app.data_dir == tmp_path


def test_cors_preflight_allows_delete_and_patch_with_content_type(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config.openai, "api_key", None)
    with TestClient(app) as client:
        for method in ("DELETE", "PATCH"):
            headers = {
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "content-type",
            }
            response = client.options("/api/v1/datasets/abc", headers=headers)
            assert response.status_code == 200
            assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"
            allowed_methods = response.headers["access-control-allow-methods"]
            assert method in allowed_methods


def test_review_database_pool_reuses_connections_and_closes_on_shutdown(tmp_path, monkeypatch, review_database):
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text("app: {title: Review Pool Test}\n", encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", config_path)
    monkeypatch.setattr(app_config.pipeline, "data_dir", tmp_path / "data")
    monkeypatch.setattr(app_config.openai, "api_key", None)

    application_name = f"review-pool-test-{uuid4().hex}"
    tagged_database_url = make_conninfo(review_database, application_name=application_name)
    monkeypatch.setattr(app_config, "review_database_url", SecretStr(tagged_database_url))

    with psycopg.connect(review_database, autocommit=True) as observer:

        def read_sessions() -> set[int]:
            rows = observer.execute(
                "SELECT pid FROM pg_stat_activity WHERE datname = current_database() AND application_name = %s",
                (application_name,),
            )
            return {pid for (pid,) in rows}

        with TestClient(app) as client:
            first_response = client.get("/api/v1/validation/reviews")
            assert first_response.status_code == 200
            initial_sessions = read_sessions()
            assert initial_sessions

            for _ in range(3):
                response = client.get("/api/v1/validation/reviews")
                assert response.status_code == 200

            assert read_sessions() == initial_sessions

        deadline = time.monotonic() + 2.0
        while read_sessions() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not read_sessions()
