import csv
import stat
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import duckdb
import pytest

from src.ingestion.bronze_store import RECORD_FIELDS
from src.ingestion.source_definition import RecordTable, SourceDefinition
from src.ingestion.source_reader import SourceImage, SourceReader


def write_csv(path, rows, encoding="utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=encoding, newline="") as file:
        csv.writer(file).writerows(rows)


def write_file(path, content=b"image"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def define(root, **changes):
    settings = {
        "name": "field_photos",
        "revision": "2026-01-01",
        "license": "CC-BY-4.0",
        "root": root,
        "tables": (RecordTable(Path("records.csv")),),
        "images": ("photos/*",),
        "columns": {"image_id": "file", "crop": "crop"},
    }
    return SourceDefinition(**settings | changes)


def read_rows(definition):
    with duckdb.connect() as connection:
        records = SourceReader(definition).read_records(connection)
        return [dict(zip(RECORD_FIELDS, row)) for row in records.fetchall()]


@pytest.fixture
def source(tmp_path):
    write_csv(tmp_path / "records.csv", [["file", "crop"], ["a.jpg", "rice"]])
    write_file(tmp_path / "photos" / "a.jpg")
    return tmp_path


def test_snapshot_identifies_the_source_revision_and_its_files(source):
    snapshot = SourceReader(define(source)).snapshot()

    assert snapshot.key == "field_photos/2026-01-01"
    assert sorted(snapshot.files) == ["photos/a.jpg", "records.csv"]
    assert "root" not in snapshot.definition


@pytest.mark.parametrize("name", ["records.csv", "photos/a.jpg"])
def test_snapshot_changes_with_a_file(source, name):
    reader = SourceReader(define(source))
    before = reader.snapshot()

    with (source / name).open("ab") as file:
        file.write(b"changed")

    assert reader.snapshot() != before


def test_snapshot_changes_with_the_definition(source):
    before = SourceReader(define(source)).snapshot()

    after = SourceReader(define(source, train_only=True)).snapshot()

    assert after != before


def test_tables_are_united_with_their_source_split(tmp_path):
    write_csv(tmp_path / "train.csv", [["file"], ["a.jpg"]])
    write_csv(tmp_path / "test.csv", [["file"], ["b.jpg"]])
    tables = (RecordTable(Path("train.csv"), "train"), RecordTable(Path("test.csv"), "test"))
    definition = define(tmp_path, tables=tables, columns={"image_id": "file"})

    rows = read_rows(definition)

    assert sorted((row["image_id"], row["source_split"]) for row in rows) == [("a.jpg", "train"), ("b.jpg", "test")]


def test_parquet_values_are_read_as_text(tmp_path):
    with duckdb.connect() as connection:
        query = "SELECT 'a.jpg' AS file, 3 AS crop, DATE '2026-01-02' AS taken"
        connection.sql(query).write_parquet(str(tmp_path / "records.PARQUET"))
    columns = {"image_id": "file", "crop": "crop", "captured_at": "taken"}
    definition = define(tmp_path, tables=(RecordTable(Path("records.PARQUET")),), columns=columns)

    [row] = read_rows(definition)

    assert (row["crop"], row["captured_at"]) == ("3", "2026-01-02")


def test_csv_text_is_kept_as_written(tmp_path):
    text = 'Lá lúa "cháy",\nbệnh gì?'
    write_csv(tmp_path / "records.csv", [["file", "question"], ["a.jpg", text]], encoding="utf-8-sig")
    columns = {"image_id": "file", "question_text": "question"}
    definition = define(tmp_path, columns=columns)

    [row] = read_rows(definition)

    assert (row["image_id"], row["question_text"]) == ("a.jpg", text)


def test_csv_quotes_after_many_plain_rows_are_read(tmp_path):
    text = 'It said "blight",\nthen stopped'
    plain_rows = [["a.jpg", "plain"]] * 30_000
    write_csv(tmp_path / "records.csv", [["file", "question"], *plain_rows, ["b.jpg", text]])
    columns = {"image_id": "file", "question_text": "question"}
    definition = define(tmp_path, columns=columns)

    rows = read_rows(definition)

    assert (len(rows), rows[-1]["question_text"]) == (30_001, text)


def test_missing_column_names_the_table_and_the_column(source):
    definition = define(source, columns={"disease": "illness"})

    with pytest.raises(ValueError, match="missing columns illness in records.csv"):
        read_rows(definition)


def test_blank_required_value_names_the_source_field_and_row_count(tmp_path):
    write_csv(tmp_path / "records.csv", [["file", "crop"], ["a.jpg", " "], ["b.jpg", ""], ["c.jpg", "rice"]])
    definition = define(tmp_path, required_values=("crop",))

    with pytest.raises(ValueError, match="2 rows of field_photos have no crop"):
        read_rows(definition)


def test_images_are_read_from_zips_and_folders_without_dotfiles(tmp_path):
    write_file(tmp_path / "photos" / "a.jpg", b"loose")
    write_file(tmp_path / "photos" / ".DS_Store")
    with ZipFile(tmp_path / "images.ZIP", "w") as archive:
        archive.writestr("train/b.jpg", b"zipped")
        archive.writestr("train/.DS_Store", b"metadata")
        archive.writestr("__MACOSX/train/._b.jpg", b"metadata")
    definition = define(
        tmp_path,
        images=(
            "photos/*",
            "images.ZIP",
        ),
    )

    images = list(SourceReader(definition).iter_images())

    assert images == [SourceImage("a.jpg", b"loose"), SourceImage("b.jpg", b"zipped")]


def test_image_pattern_without_a_match_names_the_pattern_and_the_root(source):
    definition = define(source, images=("missing/*",))

    with pytest.raises(ValueError, match=rf"missing/\* matches no file under {source}"):
        list(SourceReader(definition).iter_images())


@pytest.mark.parametrize("table_path", [Path("../outside.csv"), Path("/etc/passwd")])
def test_table_path_escaping_root_is_rejected(source, table_path):
    definition = define(source, tables=(RecordTable(table_path),))

    with pytest.raises(ValueError, match="root|within"):
        SourceReader(definition).snapshot()


def test_table_symlink_escaping_root_is_rejected(tmp_path):
    outside = tmp_path / "outside.csv"
    write_csv(outside, [["file", "crop"], ["a.jpg", "rice"]])
    root = tmp_path / "source"
    write_file(root / "photos" / "a.jpg")
    (root / "records.csv").symlink_to(outside)
    definition = define(root)

    with pytest.raises(ValueError, match="escapes root"):
        SourceReader(definition).snapshot()


@pytest.mark.parametrize("pattern", ["../outside/*", "/etc/*"])
def test_image_pattern_escaping_root_is_rejected(source, pattern):
    definition = define(source, images=(pattern,))

    with pytest.raises(ValueError, match="must stay within"):
        list(SourceReader(definition).iter_images())


def test_image_symlink_escaping_root_is_rejected(tmp_path):
    outside = tmp_path / "secret.jpg"
    write_file(outside, b"secret")
    root = tmp_path / "source"
    write_csv(root / "records.csv", [["file", "crop"], ["a.jpg", "rice"]])
    (root / "photos").mkdir(parents=True)
    (root / "photos" / "escape.jpg").symlink_to(outside)
    definition = define(root)

    with pytest.raises(ValueError, match="escapes root"):
        list(SourceReader(definition).iter_images())


@pytest.mark.parametrize("entry_name", ["../evil.jpg", "/etc/passwd", r"a\..\..\evil.jpg"])
def test_unsafe_zip_entry_path_is_rejected(tmp_path, entry_name):
    with ZipFile(tmp_path / "bad.zip", "w") as archive:
        archive.writestr(entry_name, b"payload")
    definition = define(tmp_path, images=("bad.zip",))

    with pytest.raises(ValueError, match="unsafe zip entry"):
        list(SourceReader(definition).iter_images())


def test_zip_symlink_entry_is_rejected(tmp_path):
    with ZipFile(tmp_path / "symlink.zip", "w") as archive:
        info = ZipInfo("photos/link.jpg")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "/etc/passwd")
    definition = define(tmp_path, images=("symlink.zip",))

    with pytest.raises(ValueError, match="unsafe symlink entry"):
        list(SourceReader(definition).iter_images())
