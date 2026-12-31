"""Pin run and review HTTP, persistence and concurrency contracts."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Lock
from types import SimpleNamespace

import duckdb
import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

import src.main as main_module
from src.app_config import PipelineConfig, app_config
from src.calibration.calibration_runs import CalibrationRuns
from src.datasets.schema import SelectionRequest
from src.datasets.service import DatasetService
from src.datasets.store import DatasetStore, Selection
from src.ingestion.curated_pair import CuratedColumns
from src.reviews.router import database_unavailable
from src.reviews.router import router as reviews_router
from src.reviews.schema import ReviewEvidence, ReviewItem, ReviewPage
from src.reviews.service import ReviewService
from src.runs.checkpoints import Checkpoints
from src.runs.router import router as runs_router
from src.runs.schema import RunCheckpoint, RunRequest, RunSummary
from src.runs.service import RunService
from src.validation.schema import PairVerdict, VerdictRoute, VerdictStatus

RUNS_URL = "/api/v1/runs"
REVIEWS_URL = "/api/v1/validation/reviews"
RUN_ID = "run-1"
SELECTION_ID = "selection-1"
VALID_REVIEW_ID = "00000000-0000-0000-0000-000000000000"


class RepositoryStandIn:
    """Record review queries and raise the same database errors as PostgreSQL."""

    def __init__(self) -> None:
        self.calls = []
        self.error = None
        self.initialize_error = None
        self.decision_rows = []
        self.resolved_items = []
        self.item = None
        self.item_count = 0
        self.enqueue_observer = None
        self.count_observer = None

    def initialize(self) -> None:
        self.calls.append(("initialize",))
        if self.initialize_error:
            raise self.initialize_error

    def _record(self, name, *args):
        self.calls.append((name, *args))
        if self.error:
            raise self.error

    def count_decisions(self, run_ids):
        self._record("count_decisions", tuple(run_ids))
        if self.count_observer:
            self.count_observer()
        return self.decision_rows

    def resolved(self, run_id):
        self._record("resolved", run_id)
        return self.resolved_items

    def count_items(self, run_id):
        self._record("count_items", run_id)
        return self.item_count

    def enqueue(self, items) -> None:
        saved_items = tuple(items)
        self._record("enqueue", saved_items)
        if self.enqueue_observer:
            self.enqueue_observer(saved_items)

    def get(self, review_id):
        self._record("get", str(review_id))
        return self.item

    def list_reviews(self, **filters):
        self._record("list_reviews", filters)
        return ReviewPage(items=[], total=0, counts_by_kind={})


def build_config(tmp_path: Path, *, images_root: Path | None = None) -> PipelineConfig:
    validation = None
    if images_root is not None:
        validation = {
            "judge_roles": ["judge"],
            "policy_version": "v1",
            "judge_prompt": "Judge.",
            "images_root": images_root,
        }
    return PipelineConfig.model_validate({"app": {"data_dir": tmp_path}, "validation": validation})


def build_review_service(tmp_path: Path, checkpoints: Checkpoints, repository: RepositoryStandIn) -> ReviewService:
    return ReviewService(build_config(tmp_path), repository, checkpoints)


def build_run_service(tmp_path: Path, checkpoints: Checkpoints, reviews: ReviewService | None) -> RunService:
    datasets = DatasetService(
        DatasetStore(tmp_path / "datasets", CuratedColumns()), checkpoints, CalibrationRuns(tmp_path / "calibration")
    )
    return RunService(build_config(tmp_path), {}, datasets, None, checkpoints, reviews)


def build_app(run_service: RunService | None = None, reviews: ReviewService | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_application: FastAPI):
        try:
            yield
        finally:
            if run_service is not None:
                await run_service.close()

    application = FastAPI(lifespan=lifespan)
    application.add_exception_handler(psycopg.Error, database_unavailable)
    application.state.runtimes = SimpleNamespace(current=SimpleNamespace(run_service=run_service))
    application.state.reviews = reviews
    application.include_router(runs_router, prefix="/api/v1")
    application.include_router(reviews_router, prefix="/api/v1")
    return application


def make_pair(
    run_id: str = RUN_ID, *, selection_id: str = SELECTION_ID, status: VerdictStatus = VerdictStatus.PENDING
) -> PairVerdict:
    route = VerdictRoute.HUMAN if status is VerdictStatus.PENDING else VerdictRoute.PASS
    return PairVerdict(
        pair_id="pair-1",
        image_id="image-1",
        image_reference="image-1.png",
        group_id="group-1",
        split="validation",
        question_type="diagnosis",
        question_english="What disease is this?",
        answer_english="Rust",
        answer_type="open",
        labels={"crop": "tea", "disease": "rust", "category": "disease", "severity": "mild"},
        question_vietnamese="Bệnh gì?",
        answer_vietnamese="Gỉ sắt",
        run_id=run_id,
        batch_id=selection_id,
        attempt=1,
        policy_version="v1",
        rule_flags=[],
        judges_skipped=False,
        judge_votes=[],
        route=route,
        status=status,
    )


def save_checkpoint(
    checkpoints: Checkpoints, checkpoint: RunCheckpoint, verdicts: list[PairVerdict] | None
) -> RunCheckpoint:
    checkpoints.root.mkdir(parents=True, exist_ok=True)
    checkpoints.save(checkpoint)
    if verdicts is not None:
        request = checkpoint.request
        directory = checkpoints.root / request.mode / request.run_id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "validations.jsonl").write_text(
            "".join(verdict.model_dump_json() + "\n" for verdict in verdicts), encoding="utf-8"
        )
    return checkpoint


def write_run(
    checkpoints: Checkpoints,
    run_id: str = RUN_ID,
    *,
    selection_id: str = SELECTION_ID,
    selection: Selection | None = None,
    counts: dict[str, int] | None = None,
    verdicts: list[PairVerdict] | None = None,
    status: str = "completed",
    policy_version: str | None = None,
) -> RunCheckpoint:
    dataset_id = selection.dataset_id if selection else "dataset-1"
    source = selection.source if selection else checkpoints.root / "source.parquet"
    pair_ids = selection.pair_ids if selection else ["pair-1"]
    request = RunRequest(
        run_id=run_id,
        selection_id=selection_id,
        mode="dry_run",
        processing_size=1,
        auto_repair=False,
    )
    summary = RunSummary(
        run_id=request.run_id,
        selection_id=request.selection_id,
        mode=request.mode,
        status=status,
        started_at=datetime.now(UTC),
        dataset_id=dataset_id,
        total_pairs=len(pair_ids),
        processing_size=1,
        counts_by_status=counts or {},
        usage=[],
        policy_version=policy_version,
    )
    checkpoint = RunCheckpoint(
        request=request,
        summary=summary,
        dataset_id=dataset_id,
        source=source,
        pair_ids=pair_ids,
    )
    return save_checkpoint(checkpoints, checkpoint, verdicts)


def build_executable_config(tmp_path: Path) -> PipelineConfig:
    glossary = tmp_path / "terms.csv"
    glossary.write_text("source,target\ntea,chè\nrust,gỉ sắt\n", encoding="utf-8")
    return PipelineConfig.model_validate(
        {
            "app": {"data_dir": tmp_path},
            "translation": {"source": tmp_path / "unused", "policy_version": "v1", "prompt": "Translate."},
            "validation": {"judge_roles": ["judge"], "policy_version": "v1", "judge_prompt": "Judge."},
            "translation_rules": {"english_words": ["leaf"]},
            "glossary": {"path": glossary, "version": "v1"},
        }
    )


def build_selection(tmp_path: Path) -> tuple[DatasetService, str, Selection]:
    source = tmp_path / "input.parquet"
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT 'pair-1' AS qa_id, 'image-1' AS image_id, 'group-1' AS split_group_id,
                   'val' AS split, 'diagnosis' AS question_category, 'What disease is this?' AS question,
                   'Rust' AS answer, 'tea' AS crop, 'rust' AS disease, 'disease' AS category, 'mild' AS severity
        """).write_parquet(str(source))
    datasets = DatasetService(
        DatasetStore(tmp_path / "datasets", CuratedColumns()),
        Checkpoints(tmp_path / "api-runs"),
        CalibrationRuns(tmp_path / "calibration"),
    )
    dataset = datasets.import_dataset(source.read_bytes())
    selected = datasets.select_pairs(
        SelectionRequest(dataset_id=dataset.dataset_id, sample_size=1, seed=1, method="all"), save=True
    )
    return datasets, selected.selection_id, datasets.get_selection(selected.selection_id)


def build_function_models(*, pending: bool = False) -> dict[str, FunctionModel]:
    def translate(messages, info):
        output = {"question_vietnamese": "Bệnh gì?", "answer_vietnamese": "Gỉ sắt"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, output)])

    def judge(messages, info):
        result = {"vote": "fail", "reason": "Unclear"} if pending else {"vote": "pass", "reason": "Correct"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, result)])

    return {"translation": FunctionModel(translate), "judge": FunctionModel(judge)}


def run_body(selection_id: str, run_id: str = RUN_ID, mode: str = "dry_run") -> dict:
    return {
        "run_id": run_id,
        "selection_id": selection_id,
        "mode": mode,
        "processing_size": 1,
        "auto_repair": False,
    }


def wait_for_run(client: TestClient, run_id: str = RUN_ID) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get(f"{RUNS_URL}/{run_id}")
        assert response.status_code == 200, response.text
        summary = response.json()
        if summary["status"] != "running":
            return summary
        time.sleep(0.01)
    pytest.fail(f"Run {run_id!r} did not finish")


def review_probes(client: TestClient):
    return [
        client.get(REVIEWS_URL, params={"limit": 0}),
        client.get(REVIEWS_URL, params={"status": "bogus"}),
        client.get(f"{REVIEWS_URL}/not-a-uuid"),
        client.patch(f"{REVIEWS_URL}/not-a-uuid", json={"action": "accept", "reviewer": "alice"}),
        client.get(f"{REVIEWS_URL}/{VALID_REVIEW_ID}"),
        client.patch(f"{REVIEWS_URL}/{VALID_REVIEW_ID}"),
        client.get(f"{REVIEWS_URL}/{VALID_REVIEW_ID}/image"),
    ]


@pytest.mark.parametrize(
    ("ready", "expected"),
    [
        (False, [503] * 7),
        (True, [422, 422, 422, 422, 503, 503, 503]),
    ],
    ids=["not-ready", "ready"],
)
def test_review_outage_matrix_preserves_dependency_order(tmp_path, ready, expected):
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    reviews = build_review_service(tmp_path, checkpoints, repository)
    if ready:
        reviews.ensure_ready()
        repository.calls.clear()
        repository.error = psycopg.OperationalError("down")
    else:
        repository.initialize_error = psycopg.OperationalError("down")
        repository.error = psycopg.OperationalError("down")

    with TestClient(build_app(reviews=reviews)) as client:
        responses = review_probes(client)

    assert [response.status_code for response in responses] == expected
    for response in responses:
        if response.status_code == 503:
            assert response.json() == {"detail": "The review database is unavailable."}


def test_run_reads_without_pending_never_touch_the_database(tmp_path):
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    repository.initialize_error = psycopg.OperationalError("down")
    repository.error = psycopg.OperationalError("down")
    reviews = build_review_service(tmp_path, checkpoints, repository)
    write_run(checkpoints, counts={})
    write_run(
        checkpoints,
        "run-2",
        counts={"pass": 1},
        verdicts=[make_pair("run-2", status=VerdictStatus.PASS)],
    )
    service = build_run_service(tmp_path, checkpoints, reviews)

    with TestClient(build_app(service, reviews)) as client:
        assert client.get(RUNS_URL).status_code == 200
        assert client.get(f"{RUNS_URL}/{RUN_ID}").status_code == 200
        assert client.get(f"{RUNS_URL}/{RUN_ID}/pairs").status_code == 200
        assert client.get(f"{RUNS_URL}/run-2/pairs").json()[0]["status"] == "pass"

    assert repository.calls == []


def test_run_reads_with_pending_return_503_during_an_outage(tmp_path):
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    reviews = build_review_service(tmp_path, checkpoints, repository)
    reviews.ensure_ready()
    repository.calls.clear()
    repository.error = psycopg.OperationalError("down")
    write_run(checkpoints, counts={"pending": 1}, verdicts=None)
    service = build_run_service(tmp_path, checkpoints, reviews)

    with TestClient(build_app(service, reviews)) as client:
        for suffix, query_call in [
            ("", ("count_decisions", (RUN_ID,))),
            ("/pairs", ("resolved", RUN_ID)),
        ]:
            repository.calls.clear()
            response = client.get(f"{RUNS_URL}/{RUN_ID}{suffix}")
            assert response.status_code == 503
            assert response.json() == {"detail": "The review database is unavailable."}
            assert repository.calls == [query_call]

        repository.calls.clear()
        response = client.get(RUNS_URL)
        assert response.status_code == 503
        assert repository.calls == [("count_decisions", (RUN_ID,))]


@pytest.mark.parametrize(
    ("path", "query_call"),
    [
        (RUNS_URL, ("count_decisions", (RUN_ID,))),
        (f"{RUNS_URL}/{RUN_ID}", ("count_decisions", (RUN_ID,))),
        (f"{RUNS_URL}/{RUN_ID}/pairs", ("resolved", RUN_ID)),
    ],
)
def test_pending_reads_initialize_before_querying_when_not_ready(tmp_path, path, query_call):
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    repository.item_count = 1
    reviews = build_review_service(tmp_path, checkpoints, repository)
    write_run(checkpoints, counts={"pending": 1}, verdicts=None)
    service = build_run_service(tmp_path, checkpoints, reviews)

    with TestClient(build_app(service, reviews)) as client:
        response = client.get(path)

    assert response.status_code == 200, response.text
    assert repository.calls == [("initialize",), ("count_items", RUN_ID), query_call]


def test_list_runs_makes_one_count_query_for_all_pending_runs(tmp_path):
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    reviews = build_review_service(tmp_path, checkpoints, repository)
    reviews.ensure_ready()
    repository.calls.clear()
    write_run(checkpoints, counts={"pending": 1})
    write_run(checkpoints, "run-2", counts={"pending": 2})
    write_run(checkpoints, "run-3", counts={"pass": 1})
    service = build_run_service(tmp_path, checkpoints, reviews)

    with TestClient(build_app(service, reviews)) as client:
        response = client.get(RUNS_URL)

    assert response.status_code == 200
    count_calls = [call for call in repository.calls if call[0] == "count_decisions"]
    assert len(count_calls) == 1
    assert set(count_calls[0][1]) == {RUN_ID, "run-2"}


def test_last_decision_overlays_pairs_from_raw_checkpoint_counts(tmp_path):
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    reviews = build_review_service(tmp_path, checkpoints, repository)
    reviews.ensure_ready()
    repository.calls.clear()
    pair = make_pair()
    write_run(checkpoints, counts={"pending": 1}, verdicts=[pair])
    repository.decision_rows = [(RUN_ID, "accepted", 1)]
    repository.resolved_items = [
        ReviewItem(
            run_id=RUN_ID,
            target_ids=[pair.pair_id],
            priority="P2",
            evidence=ReviewEvidence(pair=pair),
            label="accepted",
            reviewer="alice",
        )
    ]
    service = build_run_service(tmp_path, checkpoints, reviews)
    checkpoint_path = checkpoints.root / f"{RUN_ID}.json"
    saved_bytes = checkpoint_path.read_bytes()

    with TestClient(build_app(service, reviews)) as client:
        summary_response = client.get(f"{RUNS_URL}/{RUN_ID}")
        pairs_response = client.get(f"{RUNS_URL}/{RUN_ID}/pairs")

    assert summary_response.status_code == 200
    assert summary_response.json()["counts_by_status"] == {"accepted": 1}
    assert pairs_response.status_code == 200
    assert pairs_response.json()[0]["status"] == "accepted"
    assert checkpoint_path.read_bytes() == saved_bytes
    assert json.loads(saved_bytes)["summary"]["counts_by_status"] == {"pending": 1}
    assert repository.calls == [("count_decisions", (RUN_ID,)), ("resolved", RUN_ID)]


def test_unknown_fresh_and_form_run_requests_keep_their_error_contract(tmp_path):
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    repository.initialize_error = psycopg.OperationalError("down")
    repository.error = psycopg.OperationalError("down")
    reviews = build_review_service(tmp_path, checkpoints, repository)
    write_run(checkpoints, counts={}, verdicts=None)
    service = build_run_service(tmp_path, checkpoints, reviews)

    with TestClient(build_app(service, reviews)) as client:
        unknown = client.get(f"{RUNS_URL}/missing/pairs")
        fresh = client.get(f"{RUNS_URL}/{RUN_ID}/pairs")
        form = client.post(f"{RUNS_URL}/{RUN_ID}/resume", headers={"Origin": "https://example.org"})

    assert unknown.status_code == 404
    assert unknown.json() == {"detail": "Unknown run"}
    assert fresh.status_code == 200
    assert fresh.json() == []
    assert form.status_code == 415
    assert form.json() == {"detail": "Use application/json for a request from another origin."}
    assert repository.calls == []


def test_real_composition_root_answers_a_run_list_request(tmp_path, monkeypatch):
    config_path = tmp_path / "pipeline.yaml"
    config_path.write_text(f"app: {{data_dir: {tmp_path / 'data'}}}\n", encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", config_path)
    monkeypatch.setattr(app_config.openai, "api_key", None)

    with TestClient(main_module.app) as client:
        response = client.get(RUNS_URL)

    assert response.status_code == 200, response.text
    assert response.json() == []


def test_resume_count_failure_preserves_checkpoint_and_releases_lock(tmp_path):
    datasets, selection_id, selection = build_selection(tmp_path)
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    reviews = build_review_service(tmp_path, checkpoints, repository)
    reviews.ensure_ready()
    repository.calls.clear()
    write_run(checkpoints, selection_id=selection_id, selection=selection, status="failed", counts={"pending": 1})
    repository.error = psycopg.OperationalError("down")
    service = RunService(build_config(tmp_path), {}, datasets, None, checkpoints, reviews)
    checkpoint_path = checkpoints.root / f"{RUN_ID}.json"
    saved_bytes = checkpoint_path.read_bytes()

    with TestClient(build_app(service, reviews)) as client:
        response = client.post(f"{RUNS_URL}/{RUN_ID}/resume")
        with checkpoints.acquire(RUN_ID):
            pass

    assert response.status_code == 503
    assert response.json() == {"detail": "The review database is unavailable."}
    assert checkpoint_path.read_bytes() == saved_bytes
    assert repository.calls == [("count_decisions", (RUN_ID,))]


def test_run_conflict_and_input_error_texts(tmp_path):
    checkpoints = Checkpoints(tmp_path / "api-runs")
    write_run(checkpoints, "completed", status="completed")
    write_run(checkpoints, "policy", status="failed", policy_version="old")
    write_run(checkpoints, "active", status="failed")
    service = build_run_service(tmp_path, checkpoints, None)

    with TestClient(build_app(service)) as client:
        completed = client.post(f"{RUNS_URL}/completed/resume")
        duplicate = client.post(RUNS_URL, json=run_body(SELECTION_ID, "completed"))
        production = client.post(RUNS_URL, json=run_body(SELECTION_ID, "production", "production"))
        policy = client.post(f"{RUNS_URL}/policy/resume")
        lock = checkpoints.acquire("active")
        try:
            active = client.post(f"{RUNS_URL}/active/resume")
        finally:
            lock.close()
        unknown_resume = client.post(f"{RUNS_URL}/missing/resume")
        unknown_cancel = client.post(f"{RUNS_URL}/missing/cancel")
        unknown_selection = client.post(RUNS_URL, json=run_body("0" * 64, "new-run"))

    responses = [completed, duplicate, production, policy, active, unknown_resume, unknown_cancel, unknown_selection]
    assert [(response.status_code, response.json()["detail"]) for response in responses] == [
        (409, "Run already completed"),
        (409, "Run ID already exists"),
        (409, "Production requires a verified policy"),
        (409, "Run policy is no longer active"),
        (409, "Run already active"),
        (404, "Unknown run"),
        (404, "Unknown run"),
        (422, "Snapshot or selection not found"),
    ]


def test_selection_change_error_text(tmp_path, monkeypatch):
    datasets, selection_id, selection = build_selection(tmp_path)
    checkpoints = Checkpoints(tmp_path / "api-runs")
    write_run(checkpoints, selection_id=selection_id, selection=selection, status="failed")
    changed = selection.model_copy(update={"pair_ids": ["pair-2"]})
    monkeypatch.setattr(datasets, "get_selection", lambda _selection_id: changed)
    service = RunService(build_config(tmp_path), {}, datasets, None, checkpoints, None)

    with TestClient(build_app(service)) as client:
        response = client.post(f"{RUNS_URL}/{RUN_ID}/resume")

    assert response.status_code == 409
    assert response.json() == {"detail": "Selection changed after the run started"}


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("settings", "Missing pipeline settings"),
        ("translation", "Missing translation model"),
        ("judge", "Missing judge models"),
    ],
)
def test_missing_stage_error_texts(tmp_path, case, expected):
    datasets, selection_id, _selection = build_selection(tmp_path)
    checkpoints = Checkpoints(tmp_path / "api-runs")
    config = build_config(tmp_path) if case == "settings" else build_executable_config(tmp_path)
    models = build_function_models() if case == "judge" else {}
    if case == "judge":
        models.pop("judge")
    service = RunService(config, models, datasets, None, checkpoints, None)

    with TestClient(build_app(service)) as client:
        started = client.post(RUNS_URL, json=run_body(selection_id))
        assert started.status_code == 200, started.text
        summary = wait_for_run(client)

    assert summary["status"] == "failed"
    assert summary["error"] == expected


def test_foreign_worker_cancel_precedes_the_count_read(tmp_path):
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    repository.initialize_error = psycopg.OperationalError("down")
    repository.error = psycopg.OperationalError("down")
    reviews = build_review_service(tmp_path, checkpoints, repository)
    write_run(checkpoints, counts={"pending": 1}, status="running")
    service = build_run_service(tmp_path, checkpoints, reviews)
    lock = checkpoints.acquire(RUN_ID)
    try:
        with TestClient(build_app(service, reviews)) as client:
            response = client.post(f"{RUNS_URL}/{RUN_ID}/cancel")
    finally:
        lock.close()

    assert response.status_code == 409
    assert response.json() == {"detail": "Run belongs to another worker"}
    assert repository.calls == []


def test_checkpoint_save_precedes_review_enqueue_and_keeps_automated_counts(tmp_path):
    datasets, selection_id, _selection = build_selection(tmp_path)
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    config = build_executable_config(tmp_path)
    reviews = ReviewService(config, repository, checkpoints)
    reviews.ensure_ready()
    repository.calls.clear()
    service = RunService(config, build_function_models(pending=True), datasets, None, checkpoints, reviews)
    checkpoint_path = checkpoints.root / f"{RUN_ID}.json"
    observed_checkpoints = []

    def observe_saved_checkpoint(_items) -> None:
        observed_checkpoints.append(json.loads(checkpoint_path.read_bytes()))

    repository.enqueue_observer = observe_saved_checkpoint
    with TestClient(build_app(service, reviews)) as client:
        started = client.post(RUNS_URL, json=run_body(selection_id))
        assert started.status_code == 200, started.text
        completed = wait_for_run(client)
        assert completed["status"] == "completed"
        assert completed["counts_by_status"] == {"pending": 1}
        saved_bytes = checkpoint_path.read_bytes()
        repository.decision_rows = [(RUN_ID, "accepted", 1)]
        adjusted = client.get(f"{RUNS_URL}/{RUN_ID}")

    assert adjusted.json()["counts_by_status"] == {"accepted": 1}
    assert checkpoint_path.read_bytes() == saved_bytes
    assert observed_checkpoints
    assert observed_checkpoints[0]["summary"]["counts_by_status"] == {"pending": 1}
    enqueue_calls = [call for call in repository.calls if call[0] == "enqueue"]
    assert len(enqueue_calls) == 1
    items = enqueue_calls[0][1]
    assert len(items) == 1
    assert items[0].evidence.pair.status is VerdictStatus.PENDING


def test_resume_with_decisions_keeps_checkpoint_and_enqueue_counts_automated(tmp_path):
    datasets, selection_id, selection = build_selection(tmp_path)
    checkpoints = Checkpoints(tmp_path / "api-runs")
    pair = make_pair(selection_id=selection_id)
    checkpoint = write_run(
        checkpoints,
        selection_id=selection_id,
        selection=selection,
        status="failed",
        counts={"pending": 1},
        verdicts=[pair],
    )
    checkpoint.summary.validated = 1
    checkpoints.save(checkpoint)
    config = build_executable_config(tmp_path)
    repository = RepositoryStandIn()
    repository.item_count = 1
    reviews = ReviewService(config, repository, checkpoints)
    reviews.ensure_ready()
    repository.calls.clear()
    repository.decision_rows = [(RUN_ID, "accepted", 1)]
    service = RunService(config, build_function_models(), datasets, None, checkpoints, reviews)
    checkpoint_path = checkpoints.root / f"{RUN_ID}.json"

    with TestClient(build_app(service, reviews)) as client:
        response = client.post(f"{RUNS_URL}/{RUN_ID}/resume")
        assert response.status_code == 200, response.text
        assert response.json()["counts_by_status"] == {"accepted": 1}
        completed = wait_for_run(client)
        assert completed["status"] == "completed"
        saved = json.loads(checkpoint_path.read_bytes())

    assert saved["summary"]["counts_by_status"] == {"pending": 1}
    enqueue_calls = [call for call in repository.calls if call[0] == "enqueue"]
    assert len(enqueue_calls) == 1
    items = enqueue_calls[0][1]
    assert len(items) == 1
    assert items[0].evidence.pair.status is VerdictStatus.PENDING


def test_review_image_and_disabled_error_contracts(tmp_path):
    images_root = tmp_path / "images"
    images_root.mkdir()
    checkpoints = Checkpoints(tmp_path / "api-runs")
    repository = RepositoryStandIn()
    reviews = ReviewService(build_config(tmp_path, images_root=images_root), repository, checkpoints)
    reviews.ensure_ready()
    repository.calls.clear()
    pair = make_pair()
    item = ReviewItem(
        review_id=VALID_REVIEW_ID,
        run_id=RUN_ID,
        target_ids=[pair.pair_id],
        priority="P2",
        evidence=ReviewEvidence(pair=pair),
    )
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8

    with TestClient(build_app(reviews=reviews)) as client:
        unknown = client.get(f"{REVIEWS_URL}/{VALID_REVIEW_ID}")
        unknown_image = client.get(f"{REVIEWS_URL}/{VALID_REVIEW_ID}/image")
        repository.item = item
        missing_image = client.get(f"{REVIEWS_URL}/{VALID_REVIEW_ID}/image")
        (images_root / "image-1.png").write_bytes(png_bytes)
        image = client.get(f"{REVIEWS_URL}/{VALID_REVIEW_ID}/image")

    assert unknown.status_code == 404
    assert unknown.json() == {"detail": "Unknown review"}
    assert unknown_image.status_code == 404
    assert unknown_image.json() == {"detail": "Unknown review"}
    assert missing_image.status_code == 404
    assert missing_image.json() == {"detail": "The source image is unavailable."}
    assert image.status_code == 200
    assert image.content == png_bytes
    assert image.headers["content-type"] == "image/png"
    assert image.headers["x-content-type-options"] == "nosniff"

    with TestClient(build_app(reviews=None)) as client:
        disabled = client.get(REVIEWS_URL)
    assert disabled.status_code == 503
    assert disabled.json() == {"detail": "Set REVIEW_DATABASE_URL to enable human review."}


def test_cancel_during_resume_count_wait_preserves_current_behavior(tmp_path):
    """Characterize the existing race. A separate behavior PR must change it."""
    datasets, selection_id, selection = build_selection(tmp_path)
    checkpoints = Checkpoints(tmp_path / "api-runs")
    checkpoint = write_run(
        checkpoints, selection_id=selection_id, selection=selection, status="failed", counts={"pending": 1}
    )
    checkpoint.summary.validated = 1
    checkpoints.save(checkpoint)
    config = build_executable_config(tmp_path)
    repository = RepositoryStandIn()
    repository.item_count = 1
    reviews = ReviewService(config, repository, checkpoints)
    reviews.ensure_ready()
    repository.calls.clear()
    count_started = Event()
    release_count = Event()
    count_lock = Lock()
    count_calls = 0

    def block_first_count() -> None:
        nonlocal count_calls
        with count_lock:
            count_calls += 1
            first = count_calls == 1
        if first:
            count_started.set()
            assert release_count.wait(5)

    repository.count_observer = block_first_count
    service = RunService(config, build_function_models(), datasets, None, checkpoints, reviews)

    async def reproduce():
        resume_task = asyncio.create_task(service.start(RUN_ID))
        try:
            try:
                assert await asyncio.to_thread(count_started.wait, 5)
                cancelled = await service.cancel(RUN_ID)
            finally:
                release_count.set()
            await resume_task
            for _ in range(500):
                summary = await asyncio.to_thread(checkpoints.get_summary, RUN_ID)
                if summary.status != "running":
                    return cancelled, summary
                await asyncio.sleep(0.01)
            pytest.fail("Run did not finish after the count query resumed")
        finally:
            await service.close()

    cancelled, final = asyncio.run(reproduce())
    assert cancelled.status == "failed"
    assert final.status == "completed"
