import hashlib
import shutil
import stat
from datetime import datetime
from zipfile import BadZipFile, ZipFile, ZipInfo

import duckdb
import pytest

from src.ingestion.bronze_store import BronzeStore

_JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"jpeg-payload"
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"png-payload"
_WEBP_BYTES = b"RIFF\x10\x00\x00\x00WEBP" + b"webp-payload"


def _write_file(directory, name: str, content: bytes):
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _write_zip(path, entries: dict[str, bytes]):
    with ZipFile(path, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return path


def test_publish_raw_preserves_unmodified_bytes_and_malformed_tables(tmp_path):
    staging = tmp_path / "staging"
    bronze = BronzeStore(tmp_path / "bronze")
    malformed_csv = _write_file(staging, "broken.csv", b'col1,col2\n"unterminated\xff\xfe')
    malformed_parquet = _write_file(staging, "bad.parquet", b"NOT_A_PARQUET_FILE\x00\x01")
    provenance = {"source_type": "published", "upload_ids": ["u-1", "u-2"], "license": None}

    manifest = bronze.publish_raw("farm_a/v1", [malformed_csv, malformed_parquet], provenance)

    assert bronze.read_manifest("farm_a/v1") == manifest
    assert manifest["provenance"] == provenance
    assert manifest["image_count"] == 0
    assert datetime.fromisoformat(manifest["ingested_at"]).tzinfo is not None
    assert manifest["files"] == {
        "broken.csv": hashlib.sha256(b'col1,col2\n"unterminated\xff\xfe').hexdigest(),
        "bad.parquet": hashlib.sha256(b"NOT_A_PARQUET_FILE\x00\x01").hexdigest(),
    }
    assert manifest["sizes"] == {
        "broken.csv": len(b'col1,col2\n"unterminated\xff\xfe'),
        "bad.parquet": len(b"NOT_A_PARQUET_FILE\x00\x01"),
    }

    # Removing staging must not affect published Bronze files.
    shutil.rmtree(staging)
    raw = bronze.raw_files("farm_a/v1")
    assert set(raw) == {"broken.csv", "bad.parquet"}
    assert raw["broken.csv"].read_bytes() == b'col1,col2\n"unterminated\xff\xfe'
    assert raw["bad.parquet"].read_bytes() == b"NOT_A_PARQUET_FILE\x00\x01"
    assert raw["broken.csv"].parent == tmp_path / "bronze" / "sources" / "farm_a" / "v1" / "raw"


def test_publish_raw_indexes_jpeg_png_webp_and_zip_and_verifies_without_records(tmp_path):
    staging = tmp_path / "staging"
    bronze = BronzeStore(tmp_path / "bronze")
    jpeg = _write_file(staging, "leaf.jpg", _JPEG_BYTES)
    png = _write_file(staging, "stem.png", _PNG_BYTES)
    archive = _write_zip(staging / "more.zip", {"nested/fruit.webp": _WEBP_BYTES})

    manifest = bronze.publish_raw("photos/r1", [jpeg, png, archive], {"upload_ids": ["1", "2", "3"]})

    assert manifest["image_count"] == 3
    assert not (tmp_path / "bronze" / "sources" / "photos" / "r1" / "records.parquet").exists()

    with duckdb.connect() as connection:
        images = bronze.load_images("photos/r1", connection)
    assert images == {
        "leaf.jpg": hashlib.sha256(_JPEG_BYTES).hexdigest(),
        "stem.png": hashlib.sha256(_PNG_BYTES).hexdigest(),
        "fruit.webp": hashlib.sha256(_WEBP_BYTES).hexdigest(),
    }

    shutil.rmtree(staging)
    bronze.verify_images("photos/r1")


def test_verify_images_rejects_unsupported_header_on_raw_snapshot(tmp_path):
    staging = tmp_path / "staging"
    bronze = BronzeStore(tmp_path / "bronze")
    fake_jpg = _write_file(staging, "not_really.jpg", b"plain text not a jpeg")

    bronze.publish_raw("photos/bad", [fake_jpg], {"upload_ids": ["1"]})

    with pytest.raises(ValueError, match="Missing file or unsupported image header"):
        bronze.verify_images("photos/bad")


def test_publish_raw_retry_is_idempotent_and_validates_stored_files(tmp_path):
    staging = tmp_path / "staging"
    bronze = BronzeStore(tmp_path / "bronze")
    table = _write_file(staging, "qa.csv", b"q,a\nhi,there\n")
    provenance = {"upload_ids": ["u1"]}

    first = bronze.publish_raw("src/v1", [table], provenance)
    second = bronze.publish_raw("src/v1", [table], provenance)
    assert second == first

    # Tampering with published raw bytes must fail retry validation.
    published = bronze.raw_files("src/v1")["qa.csv"]
    published.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="mismatch"):
        bronze.publish_raw("src/v1", [table], provenance)


def test_publish_raw_rejects_changed_inputs_or_provenance_on_same_revision(tmp_path):
    staging = tmp_path / "staging"
    bronze = BronzeStore(tmp_path / "bronze")
    table = _write_file(staging, "qa.csv", b"q,a\n1,2\n")
    bronze.publish_raw("src/v1", [table], {"upload_ids": ["u1"]})

    with pytest.raises(ValueError, match="use a new revision"):
        bronze.publish_raw("src/v1", [table], {"upload_ids": ["u2"]})

    table.write_bytes(b"q,a\n1,3\n")
    with pytest.raises(ValueError, match="use a new revision"):
        bronze.publish_raw("src/v1", [table], {"upload_ids": ["u1"]})


def test_raw_files_detects_missing_or_tampered_files_and_unknown_key(tmp_path):
    staging = tmp_path / "staging"
    bronze = BronzeStore(tmp_path / "bronze")

    with pytest.raises(ValueError, match="not in Bronze"):
        bronze.raw_files("missing/v1")

    table = _write_file(staging, "data.jsonl", b'{"a": 1}\n')
    bronze.publish_raw("src/v1", [table], {"upload_ids": ["u1"]})
    published = bronze.raw_files("src/v1")["data.jsonl"]

    published.write_bytes(b'{"a": 2}\n')
    with pytest.raises(ValueError, match="hash mismatch"):
        bronze.raw_files("src/v1")

    published.unlink()
    with pytest.raises(ValueError, match="Missing or unsafe raw file"):
        bronze.raw_files("src/v1")


def test_publish_raw_rejects_duplicates_symlinks_unsafe_keys_and_unsafe_zips(tmp_path):
    staging = tmp_path / "staging"
    bronze = BronzeStore(tmp_path / "bronze")

    with pytest.raises(ValueError, match="At least one file"):
        bronze.publish_raw("src/v1", [], {})

    with pytest.raises(ValueError, match="Unsafe source key"):
        bronze.publish_raw("../escape/v1", [_write_file(staging, "a.csv", b"x")], {})

    # Duplicate filenames from different staging subdirectories.
    first = _write_file(staging / "a", "dup.csv", b"1")
    second = _write_file(staging / "b", "dup.csv", b"2")
    with pytest.raises(ValueError, match="Duplicate filename"):
        bronze.publish_raw("src/dup", [first, second], {})

    # Symlink escape in staged paths.
    outside = _write_file(tmp_path, "secret.txt", b"secret")
    link = staging / "link.csv"
    link.symlink_to(outside)
    with pytest.raises(ValueError, match="Symlink is not allowed"):
        bronze.publish_raw("src/sym", [link], {})

    # Unsafe ZIP member (path traversal).
    traversal_zip = _write_zip(staging / "traversal.zip", {"../evil.jpg": _JPEG_BYTES})
    with pytest.raises(ValueError, match="unsafe zip entry"):
        bronze.publish_raw("src/zip1", [traversal_zip], {})
    assert bronze.read_manifest("src/zip1") is None

    # Unsafe ZIP member (symlink).
    symlink_zip = staging / "symlink.zip"
    with ZipFile(symlink_zip, "w") as archive:
        info = ZipInfo("link.jpg")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "/etc/passwd")
    with pytest.raises(ValueError, match="unsafe symlink entry"):
        bronze.publish_raw("src/zip2", [symlink_zip], {})
    assert bronze.read_manifest("src/zip2") is None

    # Corrupt ZIP.
    corrupt_zip = _write_file(staging, "corrupt.zip", b"not a zip")
    with pytest.raises(BadZipFile):
        bronze.publish_raw("src/zip3", [corrupt_zip], {})

    # Duplicate image filename across standalone file and ZIP.
    standalone = _write_file(staging, "same.jpg", _JPEG_BYTES)
    dup_zip = _write_zip(staging / "dup_img.zip", {"folder/same.jpg": _JPEG_BYTES})
    with pytest.raises(ValueError, match="Duplicate image filename"):
        bronze.publish_raw("src/dup_img", [standalone, dup_zip], {})
    assert bronze.read_manifest("src/dup_img") is None
