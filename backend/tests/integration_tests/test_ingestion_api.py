"""Exercise raw data ingestion, verification and curated isolation through the FastAPI app."""

import hashlib
import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import duckdb
import pytest
from fastapi.testclient import TestClient

from src.app_config import app_config
from src.ingestion.bronze_store import BronzeStore
from src.main import app

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = tmp_path / "pipeline.yaml"
    config.write_text("app: {data_dir: data}\n", encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", config)
    monkeypatch.setattr(app_config.openai, "api_key", None)
    with TestClient(app) as test_client:
        yield test_client


def make_qa_parquet(tmp_path: Path) -> bytes:
    path = tmp_path / "qa.parquet"
    with duckdb.connect() as connection:
        connection.execute(
            """
            CREATE TABLE rows AS
            SELECT *, 'test' AS split, 'type' AS question_category FROM (VALUES
                ('q1', 'img1.png', 'What disease is this?', 'Leaf blight'),
                ('q2', 'img2.png', 'Is the leaf healthy?', 'No')
            ) AS t(qa_id, image_id, question, answer)
            """
        )
        connection.table("rows").write_parquet(str(path))
    return path.read_bytes()


def make_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def stage(client: TestClient, filename: str, content: bytes) -> dict:
    response = client.post(
        "/api/v1/ingestion/uploads",
        params={"filename": filename},
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 200, response.text
    return response.json()


SOURCE = "/api/v1/ingestion/sources/qa/v1"
RUNS = "/api/v1/ingestion/runs"
KEY = {"name": "qa", "revision": "v1"}


def ingest(client, files, *, name="qa", revision="v1", **settings):
    ids = [stage(client, name, data)["upload_id"] for name, data in files.items()]
    settings["upload_ids"] = ids
    endpoint = f"/api/v1/ingestion/sources/{name}/{revision}"
    assert client.put(endpoint, json=settings).json()["status"] == "READY"
    response = client.post(RUNS, json={"name": name, "revision": revision})
    assert response.json()["status"] == "INGESTED", response.text
    return response.json()


def test_bronze_preserves_mixed_files_and_replays_without_staging(client, tmp_path):
    files = {
        "qa.csv": b"question,answer,original_note\nWhich crop?,Rice,plant\nHealthy?,,No\n",
        "meta.jsonl": b'{"image_id":"001","crop":"Rice"}\n',
        "broken.parquet": b"invalid",
    }
    source = ingest(client, files, provenance="Field survey")
    assert source["verification_status"] == "NOT_REQUESTED"
    assert client.post(SOURCE + "/verification").status_code == 409
    settings = {"upload_ids": source["upload_ids"], "provenance": "Field survey"}
    staged = client.post("/api/v1/ingestion/sources/profile", json={"upload_ids": source["upload_ids"]}).json()
    assert client.put(SOURCE, json=settings).json() == source
    assert client.put(SOURCE, json=settings | {"license": "MIT"}).status_code == 409
    manifest = client.get(SOURCE + "/manifest").json()
    assert manifest["provenance"]["provenance"] == "Field survey"
    data = tmp_path / "data"
    for name, content in files.items():
        assert (data / "bronze/sources/qa/v1/raw" / name).read_bytes() == content
        assert manifest["files"][name] == hashlib.sha256(content).hexdigest()

    (data / "staging").rename(data / "offline")
    assert client.post(RUNS, json=KEY).json()["run_id"] == source["run_id"]
    with TestClient(app) as restarted:
        assert restarted.get(RUNS + "/" + source["run_id"]).json() == source
        assert restarted.get("/api/v1/ingestion/sources").json() == [source]
    profile = client.get(SOURCE + "/profile").json()
    assert profile == staged
    qa, metadata, broken = profile["tables"]
    assert broken["error"] and metadata["row_count"] == 1 and qa["row_count"] == 2
    assert qa["sample"][0]["original_note"] == "plant"
    request = {"table": "qa.csv", "columns": qa["suggestions"]}
    endpoint = SOURCE + "/silver"
    for invalid in [{"table": "../qa.csv"}, {"columns": {"question_text": "missing", "answer": "answer"}}]:
        assert client.post(endpoint, json=request | invalid).status_code == 422
    first = client.post(endpoint, json=request).json()
    assert first["accepted_count"] == first["quarantine_count"] == 1
    assert first["quarantine_sample"][0]["source_row"] == 2
    assert first["quarantine_sample"][0]["reason"] == "missing answer"
    request["columns"]["answer"] = "original_note"
    second = client.post(endpoint, json=request).json()
    assert second["run_id"] != first["run_id"]
    assert second["accepted_count"] == 2 and second["quarantine_count"] == 0
    assert client.get(endpoint).json() == [second, first]
    assert client.get(SOURCE + "/manifest").json() == manifest
    publish = {"run_id": first["run_id"], "license": "CC BY 4.0", "rights_confirmed": True}
    failed = client.post(SOURCE + "/curate", json=publish)
    assert failed.status_code == 422 and "split_group_id" in failed.text
    assert client.get("/api/v1/datasets").json() == []


@pytest.mark.parametrize("train_only", [False, True])
def test_only_eligible_joined_rows_reach_selection(client, tmp_path, train_only):
    qa = make_qa_parquet(tmp_path)
    direct = client.post("/api/v1/datasets/import", content=qa, headers={"Content-Type": "application/octet-stream"})
    assert direct.status_code == 422
    metadata = b"image_id,crop,disease,category,severity,split_group_id\nimg1.png,Rice,Blast,Fungal,Mild,001\n"
    ingest(client, {"qa.parquet": qa, "metadata.csv": metadata}, train_only=train_only)
    tables = client.get(SOURCE + "/profile").json()["tables"]
    request = {
        "table": "qa.parquet",
        "columns": tables[0]["suggestions"],
        "metadata_table": "metadata.csv",
        "metadata_columns": tables[1]["suggestions"],
    }
    run = client.post(SOURCE + "/silver", json=request).json()
    assert run["accepted_count"] == run["quarantine_count"] == 1
    assert run["sample"][0]["split_group_id"] == "001"
    assert run["quarantine_sample"][0]["reason"] == "missing metadata match"
    publish = {"run_id": run["run_id"], "license": "CC BY 4.0", "rights_confirmed": True}
    for invalid in [{"license": "Unknown"}, {"rights_confirmed": False}]:
        assert client.post(SOURCE + "/curate", json=publish | invalid).status_code == 422
    assert client.get("/api/v1/datasets").json() == []
    response = client.post(SOURCE + "/curate", json=publish)
    if train_only:
        assert response.status_code == 409 and "train" in response.text
        assert client.get("/api/v1/datasets").json() == []
        return
    assert response.status_code == 200, response.text
    dataset = response.json()
    assert dataset["total_pairs"] == 1
    saved = client.get(SOURCE + "/silver").json()[0]
    assert saved["dataset_id"] == dataset["dataset_id"] and saved["license"] == "CC BY 4.0"
    selection = {"dataset_id": dataset["dataset_id"], "method": "all", "sample_size": 1, "seed": 42}
    assert client.post("/api/v1/selections/preview", json=selection).json()["selected_pairs"] == 1
    assert client.post(SOURCE + "/curate", json=publish | {"license": "MIT"}).status_code == 409


def test_legacy_silver_run_resolves_local_source_and_keys(client, tmp_path):
    run_id = "26a04f4b-d858-4ca3-9497-a584271c1eed"
    folder = tmp_path / "data/silver/qa/v1" / run_id
    folder.mkdir(parents=True)
    saved = {
        "run_id": run_id,
        "source": "qa/v1",
        "created_at": "2026-12-01T00:00:00Z",
        "table": "a.csv",
        "columns": {"question_text": "question", "answer": "answer", "image_id": "image"},
        "metadata_table": "b.csv",
        "metadata_columns": {"image_id": "photo"},
        "accepted_count": 1,
        "quarantine_count": 0,
        "sample": [],
        "quarantine_sample": [],
    }
    path = folder / "result.json"
    path.write_text(json.dumps(saved))
    (result,) = client.get(SOURCE + "/silver").json()
    assert (result["metadata_source"], result["qa_key"], result["metadata_key"]) == ("qa/v1", "image", "photo")
    assert json.loads(path.read_bytes()) == saved


def test_join_reuses_qa_and_pins_each_metadata_revision(client, tmp_path):
    qa = (
        b"qa_id,question,answer,question_category,image_id,ref,split\n"
        b"q1,Crop?,Rice,Plant,image.png,001,test\n"
        b"q2,Crop?,Rice,Plant,other.png,002,test\n"
    )
    ingest(client, {"data.csv": qa})
    for revision, disease in [("v1", "Rust"), ("v2", "Blast")]:
        labels = f"code,crop,disease,category,severity,split_group_id\n001,Rice,{disease},Fungal,Mild,group1\n"
        ingest(client, {"data.csv": labels.encode()}, name="labels", revision=revision, train_only=revision == "v1")
    data = tmp_path / "data"
    (data / "staging").rename(data / "offline")
    bronze = data / "bronze/sources"
    originals = {path: path.read_bytes() for path in bronze.rglob("*") if path.is_file()}
    request = {
        "table": "data.csv",
        "columns": client.get(SOURCE + "/profile").json()["tables"][0]["suggestions"],
        "metadata_table": "data.csv",
        "metadata_source": "labels/v1",
        "metadata_columns": {field: field for field in ["crop", "disease", "category", "severity", "split_group_id"]},
        "qa_key": "ref",
        "metadata_key": "code",
    }
    endpoint = SOURCE + "/silver"
    first = client.post(endpoint, json=request)
    assert first.status_code == 200, first.text
    first = first.json()
    assert first["source"] == "qa/v1" and first["metadata_source"] == "labels/v1"
    assert (first["qa_key"], first["metadata_key"]) == ("ref", "code")
    assert first["accepted_count"] == first["quarantine_count"] == 1
    assert first["sample"][0]["image_id"] == "image.png"
    assert first["sample"][0]["disease"] == "Rust"
    assert first["quarantine_sample"][0]["reason"] == "missing metadata match"
    second = client.post(endpoint, json=request | {"metadata_source": "labels/v2"}).json()
    assert first["run_id"] != second["run_id"]
    assert second["sample"][0]["disease"] == "Blast"
    assert client.get(endpoint).json() == [second, first]
    assert client.get("/api/v1/ingestion/sources/labels/v1/silver").json() == []
    publish = {"license": "CC BY 4.0", "rights_confirmed": True}
    denied = client.post(SOURCE + "/curate", json=publish | {"run_id": first["run_id"]})
    assert denied.status_code == 409 and "training-only" in denied.text
    assert client.get("/api/v1/datasets").json() == []
    success = client.post(SOURCE + "/curate", json=publish | {"run_id": second["run_id"]})
    assert success.status_code == 200 and success.json()["total_pairs"] == 1
    assert {path: path.read_bytes() for path in bronze.rglob("*") if path.is_file()} == originals


def test_cross_source_join_rejects_unsafe_or_unavailable_inputs(client, tmp_path):
    ingest(client, {"a.csv": b"question,answer,image_id\nCrop?,Rice,a\n"})
    table = stage(client, "labels.csv", b"photo,crop\na,Rice\n")
    client.put("/api/v1/ingestion/sources/labels/v1", json={"upload_ids": [table["upload_id"]]})
    request = {
        "table": "a.csv",
        "columns": {"question_text": "question", "answer": "answer", "image_id": "image_id"},
        "metadata_source": "labels/v1",
        "metadata_table": "labels.csv",
        "metadata_columns": {"image_id": "photo", "crop": "crop"},
    }
    endpoint = SOURCE + "/silver"
    assert client.post(endpoint, json=request).status_code == 409
    assert client.post(endpoint, json=request | {"metadata_source": "labels/missing"}).status_code == 404
    client.post(RUNS, json={"name": "labels", "revision": "v1"})
    for invalid in [
        {"metadata_source": "../v1"},
        {"metadata_source": "labels/v1/other"},
        {"metadata_table": None},
        {"metadata_source": "qa/v1", "metadata_table": "a.csv"},
        {"metadata_table": "a.csv"},
        {"qa_key": "image_id"},
        {"metadata_key": "photo"},
        {"qa_key": "missing", "metadata_key": "photo"},
        {
            "metadata_source": None,
            "metadata_table": None,
            "metadata_columns": {},
            "qa_key": "image_id",
            "metadata_key": "photo",
        },
    ]:
        assert client.post(endpoint, json=request | invalid).status_code == 422, invalid
    assert client.get(endpoint).json() == []
    run = client.post(endpoint, json=request).json()
    assert (run["qa_key"], run["metadata_key"]) == ("image_id", "photo")
    assert run["sample"][0]["crop"] == "Rice"
    (tmp_path / "data/bronze/sources/labels/v1/raw/labels.csv").write_bytes(b"tampered")
    assert client.post(endpoint, json=request).status_code == 422
    assert client.get(endpoint).json() == [run]


def test_curated_import_still_rejects_a_group_across_splits(client):
    rows = (
        b"qa_id,question,answer,question_category,image_id,crop,disease,category,severity,split_group_id,split\n"
        b"q1,Crop?,Rice,Plant,a.png,Rice,Blast,Fungal,Mild,leaf,train\n"
        b"q2,Crop?,Rice,Plant,b.png,Rice,Blast,Fungal,Mild,leaf,test\n"
    )
    ingest(client, {"pairs.csv": rows})
    columns = client.get(SOURCE + "/profile").json()["tables"][0]["suggestions"]
    run = client.post(SOURCE + "/silver", json={"table": "pairs.csv", "columns": columns}).json()
    assert run["accepted_count"] == 2
    publish = {"run_id": run["run_id"], "license": "CC BY 4.0", "rights_confirmed": True}
    failed = client.post(SOURCE + "/curate", json=publish)
    assert failed.status_code == 422 and "group spans multiple splits" in failed.text
    assert client.get("/api/v1/datasets").json() == []


def test_archive_without_tables_and_optional_image_check(client, tmp_path):
    source = ingest(client, {"photos.zip": make_zip({"folder/leaf.png": PNG_BYTES, "readme.txt": b"survey"})})
    assert source["image_count"] == 1 and source["verification_status"] == "NOT_REQUESTED"
    assert client.get(SOURCE + "/profile").json()["tables"] == []
    assert client.post(SOURCE + "/verification").json()["verification_status"] == "VERIFIED"
    (image,) = (tmp_path / "data/bronze/images").glob("*/*")
    image.write_bytes(PNG_BYTES + b"changed")
    rechecked = client.post(SOURCE + "/verification").json()
    assert rechecked["verification_status"] == "FAILED"
    assert "hash" in rechecked["verification_issues"][0]


def test_bad_header_does_not_block_publication(client):
    source = ingest(client, {"bad.png": b"invalid image"}, image_verification=True)
    assert source["verification_status"] == "FAILED"
    manifest = client.get(SOURCE + "/manifest").json()
    assert client.post(SOURCE + "/verification").json()["verification_status"] == "FAILED"
    assert client.get(SOURCE + "/manifest").json() == manifest


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("../escape.csv", b"q,a\nhi,ok\n"),
        ("script.sh", b"echo hi"),
        ("empty.csv", b""),
    ],
)
def test_unsafe_uploads_rejected(client: TestClient, filename: str, content: bytes):
    response = client.post(
        "/api/v1/ingestion/uploads",
        params={"filename": filename},
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 422


def test_unsafe_archive_rejected(client: TestClient):
    table = stage(client, "pairs.csv", b"image_id,question,answer\nevil.png,Q?,A\n")
    bad_zip = stage(client, "traversal.zip", make_zip({"../evil.png": PNG_BYTES}))

    profile = client.post(
        "/api/v1/ingestion/sources/profile",
        json={"upload_ids": [table["upload_id"], bad_zip["upload_id"]]},
    )
    assert profile.status_code == 422


@pytest.fixture
def ready_source(client):
    table = stage(client, "test.csv", b"q,a\nWhich crop?,Rice\n")
    settings = {
        "upload_ids": [table["upload_id"]],
        "source_type": "qa_only",
        "license": "Internal",
    }
    assert client.put("/api/v1/ingestion/sources/test/v1", json=settings).json()["status"] == "READY"
    return {"name": "test", "revision": "v1"}


def test_only_one_writer_can_publish_a_revision(client, ready_source, monkeypatch):
    started, resume = Event(), Event()
    publish = BronzeStore.publish_raw

    def pause_publish(self, *args):
        started.set()
        assert resume.wait(10)
        return publish(self, *args)

    monkeypatch.setattr(BronzeStore, "publish_raw", pause_publish)
    with ThreadPoolExecutor(max_workers=1) as workers:
        first = workers.submit(client.post, "/api/v1/ingestion/runs", json=ready_source)
        try:
            assert started.wait(10)
            assert client.get("/api/v1/ingestion/sources/test/v1").json()["status"] == "INGESTING"
            assert client.get("/api/v1/ingestion/sources/test/v1/manifest").status_code == 404
            assert client.post("/api/v1/ingestion/runs", json=ready_source).status_code == 409
        finally:
            resume.set()
        assert first.result().json()["status"] == "INGESTED"


@pytest.mark.parametrize("published", [False, True])
def test_resume_after_worker_exit_at_manifest_boundary(client, ready_source, tmp_path, published):
    source_path = tmp_path / "data/sources/registry/test/v1.json"
    if published:
        result = client.post("/api/v1/ingestion/runs", json=ready_source).json()
        assert result["status"] == "INGESTED"
    # An exited worker leaves the last saved state without an active file lock.
    state = json.loads(source_path.read_bytes())
    state.update(status="INGESTING", run_id="a94a8fe4-f2c1-484b-a3fb-283059012c4c")
    source_path.write_text(json.dumps(state))
    recovered = client.get("/api/v1/ingestion/runs/" + state["run_id"]).json()
    assert recovered["status"] == ("INGESTED" if published else "FAILED")
    retried = client.post("/api/v1/ingestion/runs", json=ready_source).json()
    assert retried["run_id"] == state["run_id"]
    assert retried["status"] == "INGESTED"


def test_reject_invalid_upload_references_and_unreadable_tables(client):
    bad = stage(client, "wrong.parquet", b"not parquet")
    endpoint = "/api/v1/ingestion/sources/profile"
    assert client.post(endpoint, json={"upload_ids": [bad["upload_id"]]}).json()["tables"][0]["error"]
    assert client.post(endpoint, json={"upload_ids": ["../outside"]}).status_code == 422
    unknown = "a94a8fe4-f2c1-484b-a3fb-283059012c4c"
    assert client.post(endpoint, json={"upload_ids": [unknown]}).status_code == 404


def test_unsupported_answer_type_quarantined_without_blocking_curation(client):
    rows = (
        b"qa_id,question,answer,answer_type,question_category,image_id,crop,disease,category,severity,split_group_id,split\n"
        b"F1,Crop?,Rice,Open,Plant,a.png,Rice,Blast,Fungal,Mild,g1,train\n"
        b"F2,Describe?,Details,free_form,Plant,b.png,Rice,Blast,Fungal,Mild,g2,train\n"
    )
    ingest(client, {"pairs.csv": rows})
    columns = client.get(SOURCE + "/profile").json()["tables"][0]["suggestions"]
    run = client.post(SOURCE + "/silver", json={"table": "pairs.csv", "columns": columns}).json()
    assert run["accepted_count"] == 1
    assert run["quarantine_count"] == 1
    assert run["quarantine_sample"][0]["qa_id"] == "F2"
    assert run["quarantine_sample"][0]["reason"] == "unsupported answer_type"
    publish = {"run_id": run["run_id"], "license": "CC BY 4.0", "rights_confirmed": True}
    response = client.post(SOURCE + "/curate", json=publish)
    assert response.status_code == 200, response.text
    assert response.json()["total_pairs"] == 1
