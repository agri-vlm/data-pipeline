"""Exercise curated uploads and selection persistence through HTTP."""

import fcntl
from pathlib import Path

import duckdb
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.calibration.calibration_runs import CalibrationRuns
from src.datasets.router import router
from src.datasets.service import DatasetService
from src.datasets.store import DatasetStore
from src.ingestion.curated_pair import CuratedColumns
from src.runs.checkpoints import Checkpoints


@pytest.fixture
def client(tmp_path: Path):
    app = FastAPI()
    app.state.datasets = DatasetService(
        DatasetStore(tmp_path / "datasets", CuratedColumns()),
        Checkpoints(tmp_path / "api-runs"),
        CalibrationRuns(tmp_path / "calibration"),
    )
    app.include_router(router, prefix="/api/v1")
    with TestClient(app, base_url="http://testserver/api/v1/") as client:
        yield client


def make_parquet(root: Path, update: str = "") -> bytes:
    path = root / "source.parquet"
    with duckdb.connect() as connection:
        connection.execute("""
            CREATE TABLE pairs AS SELECT *, 'question' AS question, 'answer' AS answer,
                'leaf' AS disease, 'class' AS category, 'low' AS severity
            FROM (VALUES ('a','i','g','train','rice','type'),
                         ('b','i','g','train','rice','type'),
                         ('c','j','h','val','corn','other'),
                         ('d','k','z','held','corn','type'))
            AS rows(qa_id,image_id,split_group_id,split,crop,question_category)
        """)
        if update:
            connection.execute(update)
        connection.table("pairs").write_parquet(str(path))
    return path.read_bytes()


def upload(client: TestClient, content: bytes):
    return client.post("datasets/import", content=content, headers={"Content-Type": "application/octet-stream"})


@pytest.mark.parametrize("method", ["random", "stratified", "all"])
def test_confirm_whole_groups(client: TestClient, tmp_path: Path, method: str):
    content = make_parquet(tmp_path)
    dataset = upload(client, content).json()
    assert upload(client, content).json() == dataset
    assert client.get("datasets").json() == [dataset]
    assert dataset["splits"] == {"train": 2, "validation": 1, "held": 1}
    assert dataset["eligible_pairs"] == 3
    assert dataset["sample_pairs"] == client.get(f"datasets/{dataset['dataset_id']}/pairs?limit=3").json()
    assert [list(count.values()) for count in dataset["distribution"]] == [
        ["corn", "leaf", "other", "validation", 1],
        ["corn", "leaf", "type", "held", 1],
        ["rice", "leaf", "type", "train", 2],
    ]
    payload = dict(
        dataset_id=dataset["dataset_id"],
        method=method,
        seed=9,
        sample_size=1,
        crops=["rice"] if method != "all" else [],
        splits=[],
        question_types=[],
    )
    preview = client.post("selections/preview", json=payload).json()
    service = client.app.state.datasets
    with pytest.raises(ValueError):
        service.get_selection(preview["selection_id"])
    for _ in range(2):
        assert client.post("selections", json=payload).json() == preview
    selection = service.get_selection(preview["selection_id"])
    assert selection.source.read_bytes() == content
    assert selection.dataset_id == dataset["dataset_id"]
    assert selection.pair_ids == (["a", "b", "c"] if method == "all" else ["a", "b"])
    assert preview["selected_pairs"] == len(selection.pair_ids)
    assert [row["pair_id"] for row in preview["preview"]] == selection.pair_ids


def test_name_sources(client: TestClient, tmp_path: Path):
    headers = {"Content-Type": "application/octet-stream"}
    content = make_parquet(tmp_path)
    assert upload(client, content).json()["name"] is None
    for name in ("lúa tháng 12", "ngô"):
        assert (
            client.post("datasets/import", params={"name": name}, content=content, headers=headers).status_code == 200
        )
        assert [dataset["name"] for dataset in client.get("datasets").json()] == [name]
    assert upload(client, content).json()["name"] == "ngô"


def test_read_pairs_by_page(client: TestClient, tmp_path: Path):
    path = f"datasets/{upload(client, make_parquet(tmp_path)).json()['dataset_id']}/pairs"
    pages = [client.get(path, params={"offset": offset, "limit": 3}).json() for offset in (0, 3, 6)]
    assert [[pair["pair_id"] for pair in page] for page in pages] == [["a", "b", "c"], ["d"], []]
    assert pages[1][0] == {
        "pair_id": "d",
        "question_english": "question",
        "answer_english": "answer",
        "split": "held",
        "question_type": "type",
        "crop": "corn",
        "disease": "leaf",
    }
    assert client.get(path, params={"limit": 101}).status_code == 422
    assert client.get(f"datasets/{'a' * 64}/pairs").status_code == 404


@pytest.mark.parametrize(
    ("update", "reason"),
    [
        ("UPDATE pairs SET qa_id='a' WHERE qa_id='b'", "duplicate pair IDs"),
        ("UPDATE pairs SET split='test' WHERE qa_id='b'", "multiple splits"),
        ("UPDATE pairs SET split_group_id='x' WHERE qa_id='b'", "Inconsistent group"),
        ("UPDATE pairs SET answer=NULL WHERE qa_id='c'", "Invalid answer_english in pair c"),
        ("DELETE FROM pairs", "no pairs"),
        ("ALTER TABLE pairs DROP COLUMN question; ALTER TABLE pairs DROP COLUMN qa_id", "columns: qa_id, question"),
    ],
)
def test_reject_invalid_rows(client: TestClient, tmp_path: Path, update: str, reason: str):
    response = upload(client, make_parquet(tmp_path, update))
    assert response.status_code == 422
    assert reason in response.json()["detail"]
    assert client.get("datasets").json() == []


def test_reject_invalid_input(client: TestClient):
    assert upload(client, b"invalid").json()["detail"] == "The file is not a readable Parquet file"
    for identifier in ("../source", "a" * 64):
        payload = dict(dataset_id=identifier, method="random", seed=0, sample_size=1)
        assert client.post("selections", json=payload).status_code == 422
        with pytest.raises(ValueError):
            client.app.state.datasets.get_selection(identifier)


@pytest.mark.parametrize("method", ["random", "stratified"])
def test_repeat_sampling_across_groups(client: TestClient, tmp_path: Path, method: str):
    dataset = upload(client, make_parquet(tmp_path)).json()
    payload = dict(dataset_id=dataset["dataset_id"], method=method, seed=13, sample_size=1)
    preview = client.post("selections/preview", json=payload).json()
    assert preview["eligible_pairs"] == 3
    assert [row["pair_id"] for row in preview["preview"]] in (["a", "b"], ["c"])
    assert client.post("selections", json=payload).json() == preview
    payload.update(splits=["validation"], question_types=["other"])
    assert client.post("selections/preview", json=payload).json()["eligible_pairs"] == 1
    payload.update(crops=["rice"])
    assert client.post("selections", json=payload).status_code == 422


def test_rename_dataset_trims_and_keeps_id(client: TestClient, tmp_path: Path):
    dataset = upload(client, make_parquet(tmp_path)).json()
    dataset_id = dataset["dataset_id"]
    response = client.patch(f"datasets/{dataset_id}", json={"name": "  lúa tháng 12  "})
    assert response.status_code == 200, response.text
    renamed = response.json()
    assert renamed["dataset_id"] == dataset_id
    assert renamed["name"] == "lúa tháng 12"
    assert [d["name"] for d in client.get("datasets").json()] == ["lúa tháng 12"]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": None},
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 121},
        {"name": "ok", "extra": "field"},
    ],
)
def test_rename_dataset_rejects_invalid_body(client: TestClient, tmp_path: Path, body: dict):
    dataset = upload(client, make_parquet(tmp_path)).json()
    assert client.patch(f"datasets/{dataset['dataset_id']}", json=body).status_code == 422


def test_rename_dataset_unknown_id_returns_404(client: TestClient):
    assert client.patch(f"datasets/{'a' * 64}", json={"name": "x"}).status_code == 404
    assert client.patch("datasets/not-hex", json={"name": "x"}).status_code == 404


def test_delete_dataset_removes_files_and_selections(client: TestClient, tmp_path: Path):
    dataset = upload(client, make_parquet(tmp_path)).json()
    dataset_id = dataset["dataset_id"]
    payload = dict(dataset_id=dataset_id, method="all", seed=1, sample_size=1)
    selection = client.post("selections", json=payload).json()
    data_dir = tmp_path / "datasets"
    assert (data_dir / f"{dataset_id}.parquet").is_file()
    assert (data_dir / f"{selection['selection_id']}.json").is_file()

    response = client.delete(f"datasets/{dataset_id}")
    assert response.status_code == 200, response.text
    assert response.json() == {"dataset_id": dataset_id, "selection_ids": [selection["selection_id"]]}
    assert not (data_dir / f"{dataset_id}.parquet").exists()
    assert not (data_dir / f"{selection['selection_id']}.json").exists()
    assert client.get("datasets").json() == []


def test_delete_dataset_unknown_id_returns_404(client: TestClient):
    assert client.delete(f"datasets/{'a' * 64}").status_code == 404
    assert client.delete("datasets/not-hex").status_code == 404


def test_delete_corrupt_snapshot_repairs_listing(client: TestClient, tmp_path: Path):
    dataset = upload(client, make_parquet(tmp_path)).json()
    dataset_id = dataset["dataset_id"]
    snapshot = tmp_path / "datasets" / f"{dataset_id}.parquet"
    snapshot.write_bytes(snapshot.read_bytes() + b" ")
    # The listing reports a corrupt snapshot. A delete still accepts it as the repair.
    assert client.get("datasets").status_code == 409
    response = client.delete(f"datasets/{dataset_id}")
    assert response.status_code == 200, response.text
    assert client.get("datasets").json() == []


def test_interrupted_delete_stays_listed_and_retries(client: TestClient, tmp_path: Path):
    dataset = upload(
        client,
        make_parquet(tmp_path),
    ).json()
    dataset_id = dataset["dataset_id"]
    client.patch(f"datasets/{dataset_id}", json={"name": "named"})
    # Simulate an interrupted delete: the name file is gone but the snapshot remains.
    (tmp_path / "datasets" / f"{dataset_id}.name").unlink()
    assert len(client.get("datasets").json()) == 1
    response = client.delete(f"datasets/{dataset_id}")
    assert response.status_code == 200, response.text
    assert client.get("datasets").json() == []


def test_delete_with_held_shared_lock_returns_409(client: TestClient, tmp_path: Path):
    dataset = upload(client, make_parquet(tmp_path)).json()
    lock_path = tmp_path / "datasets" / ".lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        response = client.delete(f"datasets/{dataset['dataset_id']}")
        assert response.status_code == 409
        assert "busy" in response.json()["detail"].lower()


@pytest.mark.parametrize(
    "record", ["api-runs/run.json", "calibration/pilot/state.json", "calibration/pilot/locked.yaml"]
)
def test_unreadable_run_record_blocks_delete(client: TestClient, tmp_path: Path, record: str):
    """A record that cannot be read can still reference the dataset."""
    dataset = upload(client, make_parquet(tmp_path)).json()
    path = tmp_path / record
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    response = client.delete(f"datasets/{dataset['dataset_id']}")
    assert response.status_code == 409
    assert "not readable" in response.json()["detail"]
    assert client.get("datasets").json() == [dataset]


@pytest.mark.parametrize(
    "record", ["api-runs/run.json", "calibration/pilot/state.json", "calibration/pilot/locked.yaml"]
)
def test_run_record_with_a_read_error_blocks_delete(client: TestClient, tmp_path: Path, record: str):
    dataset = upload(client, make_parquet(tmp_path)).json()
    # A folder in place of the file gives an OSError for every user, unlike file permissions.
    (tmp_path / record).mkdir(parents=True)
    response = client.delete(f"datasets/{dataset['dataset_id']}")
    assert response.status_code == 409
    assert "not readable" in response.json()["detail"]
