"""Exercise chunk boundaries, policy checks and restart through HTTP."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from threading import Event, Thread, Timer
from types import SimpleNamespace
from uuid import UUID

import duckdb
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_ai.exceptions import ModelHTTPError, ModelQuotaExceededError
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from src.app_config import PipelineConfig
from src.calibration.calibration_runs import CalibrationRuns
from src.datasets.router import router as datasets_router
from src.datasets.schema import SelectionRequest
from src.datasets.service import DatasetService
from src.datasets.store import DatasetStore
from src.file_lock import hold_lock
from src.runs.checkpoints import Checkpoints
from src.runs.policy import ActivePolicy, hash_json
from src.runs.router import router
from src.runs.service import RunService

URL = "/api/v1/runs"


@pytest.fixture
def pipeline(tmp_path):
    source = tmp_path / "input.parquet"
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT id AS qa_id, 'image' AS image_id, 'leaf' AS split_group_id, 'val' AS split,
                   'diagnosis' AS question_category, 'What ' || id AS question, 'Red leaf spot' AS answer,
                   'tea' AS crop, 'red leaf spot' AS disease, 'disease' AS category, 'UNKNOWN' AS severity
            FROM (VALUES ('a'), ('b'), ('c')) pairs(id)
        """).write_parquet(str(source))
    glossary = tmp_path / "terms.csv"
    glossary.write_text("source,target\ntea,chè\nred leaf spot,đốm lá đỏ\n")
    config = PipelineConfig.model_validate(
        {
            "app": {"data_dir": tmp_path},
            "translation": {"source": tmp_path / "unused", "policy_version": "v1", "prompt": "Translate."},
            "validation": {"judge_roles": ["judge"], "policy_version": "v1", "judge_prompt": "Judge."},
            "translation_rules": {"english_words": ["leaf"]},
            "glossary": {"path": glossary, "version": "v1"},
        }
    )
    datasets = DatasetService(
        DatasetStore(tmp_path / "datasets", config.translation.columns),
        Checkpoints(tmp_path / "api-runs"),
        CalibrationRuns(tmp_path / "calibration"),
    )
    dataset = datasets.import_dataset(source.read_bytes())
    selection = datasets.select_pairs(
        SelectionRequest(dataset_id=dataset.dataset_id, sample_size=3, seed=1, method="all"), save=True
    )
    body = dict(
        run_id="pilot", selection_id=selection.selection_id, mode="dry_run", processing_size=1, auto_repair=False
    )
    calls = []
    entered, release = Event(), Event()

    def translate(messages, info):
        calls.append(json.loads(messages[0].parts[-1].content)["question_english"])
        if (tmp_path / "pause").exists():
            entered.set()
            assert release.wait(5)
        if len(calls) == 2 and (tmp_path / "fail").exists():
            raise RuntimeError("Interrupted")
        if (tmp_path / "no-credit").exists():
            raise ModelHTTPError.for_category(ModelQuotaExceededError, status_code=429, model_name="translator")
        output = {"question_vietnamese": "Bệnh gì?", "answer_vietnamese": "Đốm lá đỏ"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, output)])

    def judge(messages, info):
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"vote": "pass", "reason": "Correct"})])

    models = {"translation": FunctionModel(translate), "judge": FunctionModel(judge)}

    @asynccontextmanager
    async def lifespan(app):
        policy = None
        if app.state.policy:
            policy = ActivePolicy(
                app.state.policy, hash_json([config.glossary.version, sorted(config.glossary.load().items())])
            )
        run_service = RunService(config, models, datasets, policy, Checkpoints(tmp_path / "api-runs"))
        app.state.runtimes = SimpleNamespace(current=SimpleNamespace(run_service=run_service))
        app.state.datasets = datasets
        try:
            yield
        finally:
            await run_service.close()

    app = FastAPI(lifespan=lifespan)
    app.state.policy = None
    app.include_router(router, prefix="/api/v1")
    app.include_router(datasets_router, prefix="/api/v1")
    return app, body, calls, entered, release


def wait_for_run(client):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        summary = client.get(URL + "/pilot").json()
        if summary["status"] != "running":
            return summary
        time.sleep(0.01)
    pytest.fail("Run did not finish")


@pytest.mark.parametrize("size", [1, 3])
def test_resume_after_restart(pipeline, tmp_path, size):
    app, body, calls, _, _ = pipeline
    (tmp_path / "fail").touch()
    with TestClient(app) as client:
        assert client.post(URL, json=dict(body, processing_size=size)).json()["status"] == "running"
        failed = wait_for_run(client)
        assert failed["status"] == "failed"
        assert failed["processing_size"] == size
        assert len(failed["dataset_id"]) == 64
        assert failed["validated"] == (1 if size == 1 else 0)
    with TestClient(app) as client:
        assert client.post(URL + "/pilot/resume").status_code == 200
        result = wait_for_run(client)
        assert result["status"] == "completed", result
        assert result["counts_by_status"] == {"pass": 3}
        assert result["translated"] == result["validated"] == 3
        assert client.get(URL).json() == [result]
        assert [pair["pair_id"] for pair in client.get(URL + "/pilot/pairs").json()] == ["a", "b", "c"]
        assert calls == ["What a", "What b", "What b", "What c"]
        assert not (tmp_path / "runs").exists()


def test_list_newest_run_first(pipeline, tmp_path):
    app, body, *_ = pipeline
    with TestClient(app) as client:
        first = client.post(URL, json=body).json()
        wait_for_run(client)
        client.post(URL, json=dict(body, run_id="a-later-run"))
        assert [run["run_id"] for run in client.get(URL).json()] == ["a-later-run", "pilot"]
        checkpoints = Checkpoints(tmp_path / "api-runs")
        # A checkpoint from an older version has no start time.
        older = checkpoints.load("pilot")
        older.summary.started_at = None
        checkpoints.save(older)
        restored = datetime.fromisoformat(client.get(URL + "/pilot").json()["started_at"])
        assert abs(restored - datetime.fromisoformat(first["started_at"])) < timedelta(seconds=5)


def test_policy_and_ids(pipeline):
    app, body, calls, _, _ = pipeline
    body["mode"] = "production"
    with TestClient(app) as client:
        assert client.post(URL, json=body).status_code == 409
        assert client.post(URL, json=dict(body, run_id="../bad")).status_code == 422
        assert client.post(URL, json=dict(body, processing_size=0)).status_code == 422
        assert client.get(URL + "/missing").status_code == 404
        assert client.get(URL).json() == calls == []
    app.state.policy = "v1"
    with TestClient(app) as client:
        assert client.post(URL, json=body).json()["policy_version"] == "v1"
        assert wait_for_run(client)["status"] == "completed"


def test_omitted_run_id_gets_a_uuid7_default(pipeline):
    app, body, _, _, _ = pipeline
    request = {key: value for key, value in body.items() if key != "run_id"}
    with TestClient(app) as client:
        response = client.post(URL, json=request)
        assert response.status_code == 200, response.text
        run_id = response.json()["run_id"]
        assert run_id.startswith("run_")
        generated = UUID(run_id.removeprefix("run_"))
        assert generated.version == 7
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            summary = client.get(f"{URL}/{run_id}").json()
            if summary["status"] != "running":
                break
            time.sleep(0.01)
        assert summary["status"] == "completed"


def test_cancel_at_chunk_boundary(pipeline, tmp_path):
    app, body, calls, entered, release = pipeline
    (tmp_path / "pause").touch()
    with TestClient(app) as client:
        assert client.post(URL, json=body).status_code == 200
        assert entered.wait(5)
        assert client.post(URL, json=body).status_code == 409
        assert client.post(URL + "/pilot/resume").status_code == 409
        Timer(0.1, release.set).start()
        cancelled = client.post(URL + "/pilot/cancel").json()
        assert cancelled["status"] == "cancelled"
        assert cancelled["validated"] == 1
        assert client.post(URL + "/pilot/resume").status_code == 200
        assert wait_for_run(client)["status"] == "completed"
        assert calls == ["What a", "What b", "What c"]


def test_shutdown_stops_a_live_run_after_the_current_chunk(pipeline, tmp_path):
    """M1: closing the service stops a multi-chunk live run as cancelled, not completed."""
    app, body, calls, entered, release = pipeline
    (tmp_path / "pause").touch()
    client = TestClient(app)
    client.__enter__()
    assert client.post(URL, json=body).status_code == 200
    assert entered.wait(5), "The first translation did not pause"

    # Exit the app in a thread: close() marks the live run cancelled and waits for the task.
    exit_thread = Thread(target=client.__exit__, args=(None, None, None))
    exit_thread.start()
    # Let the paused translation finish. The run stops after this chunk as cancelled.
    release.set()
    exit_thread.join(5)
    assert not exit_thread.is_alive()

    # The run was cancelled after the first chunk, not run to completion.
    checkpoints = Checkpoints(tmp_path / "api-runs")
    summary = checkpoints.get_summary("pilot")
    assert summary is not None
    assert summary.status == "cancelled"
    assert summary.validated == 1
    assert summary.validated < summary.total_pairs


def test_cancel_after_worker_crash(pipeline, tmp_path):
    app, body, _, _, _ = pipeline
    with TestClient(app) as client:
        client.post(URL, json=body)
        wait_for_run(client)
        checkpoints = Checkpoints(tmp_path / "api-runs")
        checkpoint = checkpoints.load("pilot")
        checkpoint.summary.status = "running"
        checkpoints.save(checkpoint)
        cancelled = client.post(URL + "/pilot/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json() == client.get(URL + "/pilot").json()
        assert cancelled.json()["status"] == "failed"


def test_count_tokens_across_a_resume(pipeline, tmp_path):
    app, body, _, _, _ = pipeline
    (tmp_path / "fail").touch()
    with TestClient(app) as client:
        client.post(URL, json=body)
        before = wait_for_run(client)["usage"]
        client.post(URL + "/pilot/resume")
        after = wait_for_run(client)["usage"]
    # The fixture has no prices, so the cost stays unknown.
    assert len(before) == len(after) == 2
    for first, total in zip(before, after, strict=True):
        assert 0 < first["input_tokens"] < total["input_tokens"]
        assert total["cost_usd"] is None


def test_run_without_token_counts_stays_uncounted(pipeline, tmp_path):
    app, body, _, _, _ = pipeline
    (tmp_path / "fail").touch()
    with TestClient(app) as client:
        client.post(URL, json=body)
        wait_for_run(client)
        checkpoints = Checkpoints(tmp_path / "api-runs")
        checkpoint = checkpoints.load("pilot")
        checkpoint.summary.usage = None
        checkpoints.save(checkpoint)
        client.post(URL + "/pilot/resume")
        result = wait_for_run(client)
    assert result["status"] == "completed"
    assert result["usage"] is None


def test_report_an_account_without_credit(pipeline, tmp_path):
    app, body, _, _, _ = pipeline
    (tmp_path / "no-credit").touch()
    with TestClient(app) as client:
        client.post(URL, json=body)
        result = wait_for_run(client)
    assert result["status"] == "failed"
    assert "no credit" in result["error"]
    assert result["usage"][0]["quota_error"] == "quota_exceeded"


def test_reject_glossary_change_after_activation(pipeline, tmp_path):
    app, body, calls, _, _ = pipeline
    app.state.policy = "v1"
    with TestClient(app) as client:
        (tmp_path / "terms.csv").write_text("source,target\ntea,trà\n")
        assert client.post(URL, json=dict(body, mode="production")).status_code == 200
        result = wait_for_run(client)
        assert result["status"] == "failed"
        assert "glossary" in result["error"]
        assert not calls


@pytest.mark.parametrize("suffix", ["json", "parquet"])
def test_reject_changed_inputs_on_resume(pipeline, tmp_path, suffix):
    app, body, calls, _, _ = pipeline
    (tmp_path / "fail").touch()
    with TestClient(app) as client:
        assert client.post(URL, json=body).status_code == 200
        assert wait_for_run(client)["status"] == "failed"
        source = next((tmp_path / "datasets").glob(f"*.{suffix}"))
        source.write_bytes(source.read_bytes() + b" ")
        assert client.post(URL + "/pilot/resume").status_code == 409
        assert len(calls) == 2


def test_reject_form_resume(pipeline):
    app, *_ = pipeline
    with TestClient(app) as client:
        assert client.post(URL + "/pilot/resume", headers={"Origin": "https://example.org"}).status_code == 415


@pytest.mark.parametrize("status", ["running", "completed", "failed", "cancelled"])
def test_run_referencing_dataset_does_not_block_soft_delete(tmp_path, monkeypatch, status):
    """AC 1: A run in any state that references a dataset does not block its soft delete."""
    from src.app_config import app_config
    from src.main import app
    from src.runs.schema import RunCheckpoint, RunRequest, RunSummary

    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(f"app: {{data_dir: {tmp_path / 'data'}}}\n", encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", config_path)
    monkeypatch.setattr(app_config.openai, "api_key", None)

    with TestClient(app) as client:
        source = tmp_path / "source.parquet"
        with duckdb.connect() as connection:
            connection.sql("""
                SELECT 'a' AS qa_id, 'img' AS image_id, 'grp' AS split_group_id, 'train' AS split,
                       'diagnosis' AS question_category, 'What?' AS question, 'Answer' AS answer,
                       'tea' AS crop, 'rust' AS disease, 'disease' AS category, 'mild' AS severity
            """).write_parquet(str(source))
        response = client.post(
            "/api/v1/datasets/import",
            content=source.read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        )
        dataset_id = response.json()["dataset_id"]
        selection = client.post(
            "/api/v1/selections",
            json={"dataset_id": dataset_id, "sample_size": 1, "seed": 1, "method": "all"},
        ).json()

        # Write a checkpoint directly to simulate a run in the given state.
        checkpoints = Checkpoints(tmp_path / "data" / "api-runs")
        checkpoints.root.mkdir(parents=True, exist_ok=True)
        summary = RunSummary(
            run_id="referencing-run",
            selection_id=selection["selection_id"],
            mode="dry_run",
            status=status,
            dataset_id=dataset_id,
            total_pairs=1,
            processing_size=1,
            policy_version=None,
        )
        request = RunRequest(
            run_id="referencing-run",
            selection_id=selection["selection_id"],
            mode="dry_run",
            processing_size=1,
            auto_repair=False,
        )
        checkpoint = RunCheckpoint(
            request=request,
            summary=summary,
            dataset_id=dataset_id,
            source=tmp_path / "data" / "datasets" / f"{dataset_id}.parquet",
            pair_ids=["a"],
        )
        checkpoints.save(checkpoint)

        response = client.delete(f"/api/v1/datasets/{dataset_id}")
        assert response.status_code == 200, response.text
        assert client.get("/api/v1/datasets").json() == []


def test_dataset_deleted_during_start_leaves_no_run(pipeline, tmp_path, monkeypatch):
    app, body, calls, _, _ = pipeline
    get_selection = DatasetService.get_selection

    def get_then_delete(self, selection_id):
        selection = get_selection(self, selection_id)
        self.delete_dataset(selection.dataset_id)
        return selection

    monkeypatch.setattr(DatasetService, "get_selection", get_then_delete)
    with TestClient(app) as client:
        response = client.post(URL, json=body)
        assert response.status_code == 409
        assert "deleted before the run started" in response.json()["detail"]
        assert client.get(URL).json() == []
    assert not list((tmp_path / "api-runs").glob("*.json"))
    assert not calls


def test_run_start_waits_for_a_delete_without_blocking_the_api(pipeline, tmp_path):
    app, body, *_ = pipeline
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as executor:
        with hold_lock(tmp_path / "datasets" / ".lock", exclusive=True):
            start = executor.submit(client.post, URL, json=body)
            with pytest.raises(TimeoutError):
                start.result(timeout=0.5)
            assert executor.submit(client.get, URL).result(timeout=5).json() == []
        assert start.result(timeout=5).status_code == 200
        assert wait_for_run(client)["status"] == "completed"


def test_new_run_on_deleted_dataset_returns_409(pipeline, tmp_path):
    """AC 3: Starting a new run on a deleted dataset is refused with a conflict."""
    app, body, calls, _, _ = pipeline
    with TestClient(app) as client:
        # The fixture already imported a dataset and saved a selection.
        dataset_id = client.app.state.datasets.store.list_ids()[0]
        response = client.delete(f"/api/v1/datasets/{dataset_id}")
        assert response.status_code == 200, response.text

        response = client.post(URL, json=body)
        assert response.status_code == 409
        assert "deleted" in response.json()["detail"].lower()
        assert not calls


def test_resume_run_on_deleted_dataset_works(pipeline, tmp_path):
    """AC 2: A run that used a deleted dataset resumes and completes as before."""
    app, body, calls, _, _ = pipeline
    (tmp_path / "fail").touch()
    with TestClient(app) as client:
        assert client.post(URL, json=body).status_code == 200
        failed = wait_for_run(client)
        assert failed["status"] == "failed"

        dataset_id = failed["dataset_id"]
        response = client.delete(f"/api/v1/datasets/{dataset_id}")
        assert response.status_code == 200, response.text

        # Resume still works: the snapshot file stays on disk for existing runs.
        assert client.post(URL + "/pilot/resume").status_code == 200
        result = wait_for_run(client)
        assert result["status"] == "completed", result
        assert result["counts_by_status"] == {"pass": 3}
