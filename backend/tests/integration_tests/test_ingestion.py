import csv
import json
from pathlib import Path
from zipfile import ZipFile

import duckdb
import pytest

from src.ingestion.bronze_store import BronzeStore
from src.ingestion.service import IngestionService
from src.ingestion.source_definition import RecordTable, SourceDefinition

COLUMNS = {"image_id": "image", "question_text": "question", "answer": "answer"}


@pytest.fixture
def bronze_root(tmp_path):
    return tmp_path / "bronze"


@pytest.fixture
def service(bronze_root):
    return IngestionService(BronzeStore(bronze_root))


def write_csv(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(header)
        writer.writerows(rows)


def write_parquet(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE qa (image VARCHAR, question VARCHAR, answer VARCHAR)")
        connection.executemany("INSERT INTO qa VALUES (?, ?, ?)", rows)
        connection.table("qa").write_parquet(str(path))


def write_zip(path, images):
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        for name, content in images.items():
            archive.writestr(name, content)


def published_qa(root):
    write_parquet(root / "train.parquet", [("a.jpg", "What is shown?", "a leaf"), ("b.jpg", "Which crop?", "rice")])
    write_parquet(root / "test.parquet", [("c.jpg", "Is it healthy?", "no")])
    write_zip(root / "images_1.zip", {"photos/a.jpg": b"first", "photos/b.jpg": b"second"})
    write_zip(root / "images_2.zip", {"photos/c.jpg": b"first"})
    return SourceDefinition(
        name="published_qa",
        revision="1",
        license="open",
        root=root,
        tables=(
            RecordTable(Path("train.parquet"), "train"),
            RecordTable(Path("test.parquet"), "test"),
        ),
        images=("images_*.zip",),
        columns=COLUMNS,
    )


def field_photos(root, rows, names=("a.jpg", "b.jpg", "c.jpg"), patterns=("photos/*",)):
    write_csv(root / "photos.csv", ["image"], rows)
    for name in names:
        (root / "photos").mkdir(exist_ok=True)
        (root / "photos" / name).write_bytes(name.encode())
    return SourceDefinition(
        name="field_photos",
        revision="1",
        license="open",
        root=root,
        tables=(RecordTable(Path("photos.csv")),),
        images=patterns,
        columns={"image_id": "image"},
    )


def extra_qa(root, rows):
    write_csv(root / "qa.csv", ["image", "question", "answer"], rows)
    return SourceDefinition(
        name="extra_qa",
        revision="1",
        license="open",
        root=root,
        tables=(RecordTable(Path("qa.csv")),),
        image_source="field_photos/1",
        train_only=True,
        columns=COLUMNS,
    )


def read_rows(manifest_path, table):
    with duckdb.connect() as connection:
        return connection.read_parquet(str(manifest_path.parent / f"{table}.parquet")).fetchall()


def read_manifest(manifest_path):
    return json.loads(manifest_path.read_text())


def modification_times(root):
    return {path: path.stat().st_mtime_ns for path in root.rglob("*")}


def stored_images(bronze_root):
    return sorted(path.read_bytes() for path in (bronze_root / "images").rglob("*") if path.is_file())


def test_a_published_source_reads_every_split_table_and_zip(tmp_path, service):
    manifest_path = service.ingest(published_qa(tmp_path / "source"))

    manifest = read_manifest(manifest_path)
    assert (manifest["record_count"], manifest["image_count"]) == (3, 3)
    assert sorted(name for name, _ in read_rows(manifest_path, "images")) == ["a.jpg", "b.jpg", "c.jpg"]


def test_identical_images_are_stored_once(tmp_path, bronze_root, service):
    service.ingest(published_qa(tmp_path / "source"))

    assert stored_images(bronze_root) == [b"first", b"second"]


def test_a_rerun_returns_the_same_manifest_and_writes_nothing(tmp_path, bronze_root, service):
    definition = published_qa(tmp_path / "source")
    manifest_path = service.ingest(definition)
    before = modification_times(bronze_root)

    assert service.ingest(definition) == manifest_path
    assert modification_times(bronze_root) == before


def test_a_changed_image_needs_a_new_revision(tmp_path, service):
    root = tmp_path / "source"
    definition = field_photos(root, [["a.jpg"]])
    service.ingest(definition)
    (root / "photos" / "a.jpg").write_bytes(b"changed")

    with pytest.raises(ValueError, match="field_photos/1 .* use a new revision"):
        service.ingest(definition)


def test_field_photos_are_ingested_without_questions(tmp_path, service):
    definition = field_photos(tmp_path / "source", [["a.jpg"], ["b.jpg"]])

    manifest_path = service.ingest(definition)

    manifest = read_manifest(manifest_path)
    assert (manifest["image_count"], manifest["images_without_question_count"]) == (3, 3)
    assert sorted(name for name, _ in read_rows(manifest_path, "images")) == ["a.jpg", "b.jpg", "c.jpg"]


def test_extra_qa_holds_only_the_images_it_refers_to(tmp_path, bronze_root, service):
    service.ingest(field_photos(tmp_path / "photos", [["a.jpg"]]))

    manifest_path = service.ingest(extra_qa(tmp_path / "qa", [["b.jpg", "What is shown?", "a leaf"]]))

    assert [name for name, _ in read_rows(manifest_path, "images")] == ["b.jpg"]
    manifest = read_manifest(manifest_path)
    assert (manifest["definition"]["train_only"], manifest["images_without_question_count"]) == (True, 0)
    assert len(stored_images(bronze_root)) == 3


def test_a_missing_image_leaves_no_manifest(tmp_path, bronze_root, service):
    definition = field_photos(tmp_path / "source", [["a.jpg"], ["lost.jpg"]])

    with pytest.raises(ValueError, match=r"field_photos: 1 images are missing, such as \['lost.jpg'\]"):
        service.ingest(definition)

    assert list(bronze_root.rglob("manifest.json")) == []


def test_a_duplicate_image_name_is_rejected(tmp_path, bronze_root, service):
    root = tmp_path / "source"
    write_zip(root / "more.zip", {"a.jpg": b"other"})
    definition = field_photos(root, [["a.jpg"]], patterns=("photos/*", "more.zip"))

    with pytest.raises(ValueError, match=r"field_photos: 1 image names occur more than once, such as \['a.jpg'\]"):
        service.ingest(definition)

    assert list(bronze_root.rglob("manifest.json")) == []


def test_a_record_without_an_image_id_is_kept(tmp_path, service):
    definition = field_photos(tmp_path / "source", [["a.jpg"], [""], ["  "]])

    manifest_path = service.ingest(definition)

    assert read_manifest(manifest_path)["record_count"] == 3


def test_an_interrupted_run_can_be_rerun(tmp_path, service):
    definition = published_qa(tmp_path / "source")
    manifest_path = service.ingest(definition)
    # An interruption before the last write leaves the tables without a manifest.
    manifest_path.unlink()

    assert service.ingest(definition) == manifest_path
    assert read_manifest(manifest_path)["record_count"] == 3


def test_qa_only_source_ingests_without_images_and_keeps_raw_image_ids(tmp_path, bronze_root, service):
    root = tmp_path / "qa_only"
    write_csv(
        root / "qa.csv",
        ["image", "question", "answer"],
        [
            ["raw_ref_1.jpg", "What disease is this?", "blast"],
            ["", "How to treat it?", "fungicide"],
        ],
    )
    definition = SourceDefinition(
        name="text_qa",
        revision="1",
        license="open",
        root=root,
        tables=(RecordTable(Path("qa.csv")),),
        columns=COLUMNS,
        qa_only=True,
    )

    manifest_path = service.ingest(definition)

    manifest = read_manifest(manifest_path)
    assert manifest["record_count"] == 2
    assert manifest["image_count"] == 0
    assert manifest["images_without_question_count"] == 0
    assert manifest["definition"]["qa_only"] is True
    assert read_rows(manifest_path, "images") == []
    assert not (bronze_root / "images").exists()
    with duckdb.connect() as connection:
        image_ids = [
            row[0]
            for row in connection.read_parquet(str(manifest_path.parent / "records.parquet"))
            .select("image_id")
            .fetchall()
        ]
    assert image_ids == ["raw_ref_1.jpg", None]


def test_qa_only_repeat_ingest_returns_same_manifest_and_writes_nothing(tmp_path, bronze_root, service):
    root = tmp_path / "qa_only"
    write_csv(root / "qa.csv", ["question", "answer"], [["What crop?", "rice"]])
    definition = SourceDefinition(
        name="text_qa",
        revision="1",
        license="open",
        root=root,
        tables=(RecordTable(Path("qa.csv")),),
        columns={"question_text": "question", "answer": "answer"},
        qa_only=True,
    )
    manifest_path = service.ingest(definition)
    before = modification_times(bronze_root)

    assert service.ingest(definition) == manifest_path
    assert modification_times(bronze_root) == before


def test_a_source_delete_cannot_sweep_images_during_ingestion(tmp_path, bronze_root, monkeypatch):
    bronze = BronzeStore(bronze_root)
    write_snapshot = bronze.write_snapshot

    def write_under_lock(*arguments):
        with pytest.raises(BlockingIOError), bronze.lock(exclusive=True):
            pass
        return write_snapshot(*arguments)

    monkeypatch.setattr(bronze, "write_snapshot", write_under_lock)
    assert IngestionService(bronze).ingest(published_qa(tmp_path / "source")).is_file()
