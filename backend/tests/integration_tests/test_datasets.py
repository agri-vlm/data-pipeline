"""Exercise curated uploads and selection persistence through HTTP."""

from pathlib import Path

import duckdb
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.datasets.router import router
from src.datasets.service import DatasetService
from src.ingestion.curated_pair import CuratedColumns


@pytest.fixture
def client(tmp_path: Path):
    app = FastAPI()
    app.state.datasets = DatasetService(tmp_path / "datasets", CuratedColumns())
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
