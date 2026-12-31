import hashlib
import json

import duckdb
import pytest

from src.ingestion.bronze_store import BronzeStore, Snapshot


@pytest.fixture
def connection():
    with duckdb.connect() as connection:
        yield connection


def snapshot(license="open", files=None):
    return Snapshot("field_photos/1", {"license": license}, files or {"table.csv": "aaa"})


def records(connection, *rows):
    empty = "SELECT NULL::VARCHAR AS image_id, NULL::VARCHAR AS question_text WHERE false"
    selects = [f"SELECT {image_id}, {question}" for image_id, question in rows]
    return connection.sql(" UNION ALL ".join([empty, *selects]))


def stored_files(root):
    return sorted(path for path in root.rglob("*") if path.is_file())


def test_an_image_is_stored_once_at_its_hash(tmp_path):
    store = BronzeStore(tmp_path)
    expected = hashlib.sha256(b"leaf").hexdigest()

    assert [store.store_image(b"leaf"), store.store_image(b"leaf")] == [expected, expected]
    assert stored_files(tmp_path) == [tmp_path / "images" / expected[:2] / expected]
    assert stored_files(tmp_path)[0].read_bytes() == b"leaf"


def test_an_absent_snapshot_is_not_found(tmp_path):
    assert BronzeStore(tmp_path).find_snapshot(snapshot()) is None


def test_a_snapshot_with_matching_inputs_is_found(tmp_path, connection):
    store = BronzeStore(tmp_path)
    manifest_path = store.write_snapshot(snapshot(), records(connection), {}, connection)

    assert store.find_snapshot(snapshot()) == manifest_path


@pytest.mark.parametrize("changed", [{"license": "closed"}, {"files": {"table.csv": "bbb"}}])
def test_a_snapshot_with_changed_inputs_is_rejected(tmp_path, connection, changed):
    store = BronzeStore(tmp_path)
    store.write_snapshot(snapshot(), records(connection), {}, connection)

    with pytest.raises(ValueError, match="field_photos/1 .* use a new revision"):
        store.find_snapshot(snapshot(**changed))


def test_a_snapshot_holds_its_records_images_and_counts(tmp_path, connection):
    rows = records(connection, ("'asked.jpg'", "'What is shown?'"), ("'blank.jpg'", "'  '"), ("'silent.jpg'", "NULL"))
    images = {"asked.jpg": "a", "blank.jpg": "b", "silent.jpg": "c", "unused.jpg": "d"}

    manifest_path = BronzeStore(tmp_path).write_snapshot(snapshot(), rows, images, connection)

    directory = tmp_path / "sources" / "field_photos" / "1"
    assert manifest_path == directory / "manifest.json"
    assert json.loads(manifest_path.read_text()) == {
        "definition": {"license": "open"},
        "files": {"table.csv": "aaa"},
        "record_count": 3,
        "image_count": 4,
        "images_without_question_count": 3,
    }
    assert len(connection.read_parquet(str(directory / "records.parquet")).fetchall()) == 3
    assert BronzeStore(tmp_path).load_images("field_photos/1", connection) == images


def test_an_empty_image_table_has_text_columns(tmp_path, connection):
    BronzeStore(tmp_path).write_snapshot(snapshot(), records(connection), {}, connection)

    table = connection.read_parquet(str(tmp_path / "sources" / "field_photos" / "1" / "images.parquet"))
    assert [str(column_type) for column_type in table.types] == ["VARCHAR", "VARCHAR"]
    assert table.fetchall() == []


def test_a_failed_write_leaves_no_temporary_file(tmp_path, connection):
    directory = tmp_path / "sources" / "field_photos" / "1"
    # A directory in the place of the manifest makes the final rename fail.
    (directory / "manifest.json").mkdir(parents=True)

    with pytest.raises(OSError):
        BronzeStore(tmp_path).write_snapshot(snapshot(), records(connection), {}, connection)

    assert sorted(path.name for path in directory.iterdir()) == ["images.parquet", "manifest.json", "records.parquet"]


def test_images_of_an_unknown_snapshot_cannot_be_loaded(tmp_path, connection):
    with pytest.raises(ValueError, match="image source field_photos/9 is not in Bronze"):
        BronzeStore(tmp_path).load_images("field_photos/9", connection)


def test_delete_removes_snapshot_and_unreferenced_images(tmp_path, connection):
    store = BronzeStore(tmp_path)
    hash_a, hash_b = "a" * 64, "b" * 64
    store.write_snapshot(snapshot(), records(connection), {"a.png": hash_a, "b.png": hash_b}, connection)
    for digest in (hash_a, hash_b):
        path = tmp_path / "images" / digest[:2] / digest
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"image")

    store.delete("field_photos/1")

    assert not (tmp_path / "sources/field_photos/1").exists()
    assert not (tmp_path / "images" / "aa" / hash_a).exists()
    assert not (tmp_path / "images" / "bb" / hash_b).exists()


def test_delete_keeps_images_shared_with_another_snapshot(tmp_path, connection):
    store = BronzeStore(tmp_path)
    shared_hash = "c" * 64
    other_hash = "d" * 64
    store.write_snapshot(snapshot(), records(connection), {"a.png": shared_hash}, connection)
    other = Snapshot("field_photos/2", {"license": "open"}, {"table.csv": "aaa"})
    store.write_snapshot(other, records(connection), {"b.png": shared_hash, "c.png": other_hash}, connection)
    for digest in (shared_hash, other_hash):
        path = tmp_path / "images" / digest[:2] / digest
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"image")

    store.delete("field_photos/1")

    assert not (tmp_path / "sources/field_photos/1").exists()
    assert (tmp_path / "sources/field_photos/2").exists()
    # The shared image survives because field_photos/2 still references it.
    assert (tmp_path / "images" / "cc" / shared_hash).exists()
    assert (tmp_path / "images" / "dd" / other_hash).exists()


def test_delete_aborts_when_another_snapshot_is_unreadable(tmp_path, connection):
    store = BronzeStore(tmp_path)
    store.write_snapshot(snapshot(), records(connection), {"a.png": "a" * 64}, connection)
    other_dir = tmp_path / "sources/field_photos/2"
    other_dir.mkdir(parents=True)
    (other_dir / "manifest.json").write_text("{}")
    (other_dir / "images.parquet").write_bytes(b"not a parquet file")

    with pytest.raises(duckdb.Error):
        store.delete("field_photos/1")

    # Nothing was deleted.
    assert (tmp_path / "sources/field_photos/1/manifest.json").exists()


def test_delete_ignores_linked_folders_and_foreign_files(tmp_path, connection):
    store = BronzeStore(tmp_path / "bronze")
    store.write_snapshot(snapshot(), records(connection), {"a.png": "a" * 64}, connection)
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = outside / ("e" * 64)
    linked.write_bytes(b"keep")
    shard = tmp_path / "bronze/images/aa"
    shard.mkdir(parents=True)
    foreign = shard / "notes.txt"
    foreign.write_bytes(b"keep")
    (shard / ("a" * 64)).write_bytes(b"image")
    (shard.parent / "ee").symlink_to(outside)

    store.delete("field_photos/1")

    assert linked.is_file()
    assert [path.name for path in shard.iterdir()] == ["notes.txt"]
