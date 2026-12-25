"""Bronze storage: original images by content hash, and one immutable snapshot per source revision."""

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, fields
from pathlib import Path

import duckdb


@dataclass(frozen=True, slots=True)
class RawRecord:
    """One source row with its values as the source wrote them; declares the columns of `records.parquet`."""

    qa_id: str | None
    image_id: str | None
    image_path: str | None
    crop: str | None
    disease: str | None
    category: str | None
    severity: str | None
    question_text: str | None
    answer: str | None
    answer_type: str | None
    question_category: str | None
    cognitive_level: str | None
    dataset_source: str | None
    source_split: str | None
    group_key: str | None
    capture_setting: str | None
    captured_at: str | None


RECORD_FIELDS = tuple(record_field.name for record_field in fields(RawRecord))


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Identity of one source revision, and the inputs it was built from.

    Attributes:
        key: `<name>/<revision>`, already validated as safe path segments.
        definition: JSON-mode dump of the source definition without its root.
        files: SHA-256 of each table and image file, keyed by its path relative to the root.
    """

    key: str
    definition: dict[str, object]
    files: dict[str, str]


class BronzeStore:
    """Stores images and source snapshots under one root directory."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def find_snapshot(self, snapshot: Snapshot) -> Path | None:
        """Looks up a complete snapshot of the same revision.

        Args:
            snapshot: Identity of the revision and its current inputs.

        Returns:
            Path of the stored manifest, or `None` if the revision is not stored yet.

        Raises:
            ValueError: The revision is stored with a different definition or different files.
        """
        manifest_path = self._directory(snapshot.key) / "manifest.json"
        if not manifest_path.exists():
            return None
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (manifest["definition"], manifest["files"]) != (snapshot.definition, snapshot.files):
            raise ValueError(f"{snapshot.key} is already stored with different inputs; use a new revision")
        return manifest_path

    def load_images(self, key: str, connection: duckdb.DuckDBPyConnection) -> dict[str, str]:
        """Reads the image table of a stored snapshot.

        Args:
            key: `<name>/<revision>` of the snapshot.
            connection: Connection that reads the table.

        Returns:
            SHA-256 of each image, keyed by image ID.

        Raises:
            ValueError: Bronze has no complete snapshot with this key.
        """
        directory = self._directory(key)
        if not (directory / "manifest.json").exists():
            raise ValueError(f"image source {key} is not in Bronze")
        return dict(connection.read_parquet(str(directory / "images.parquet")).fetchall())

    def store_image(self, content: bytes) -> str:
        """Stores one image, unless an identical one is already there.

        Args:
            content: Bytes of the image file.

        Returns:
            SHA-256 of the content, which names the stored file.
        """
        content_hash = hashlib.sha256(content).hexdigest()
        path = self._root / "images" / content_hash[:2] / content_hash
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            self._write_whole(path, content)
        return content_hash

    def write_snapshot(
        self,
        snapshot: Snapshot,
        records: duckdb.DuckDBPyRelation,
        images: dict[str, str],
        connection: duckdb.DuckDBPyConnection,
    ) -> Path:
        """Writes `records.parquet`, `images.parquet` and `manifest.json` of one revision.

        Args:
            snapshot: Identity of the revision and its inputs.
            records: Rows with the fields of `RawRecord`.
            images: SHA-256 of each image of the snapshot, keyed by image ID.
            connection: Connection that writes the image table.

        Returns:
            Path of the written manifest.
        """
        directory = self._directory(snapshot.key)
        directory.mkdir(parents=True, exist_ok=True)
        records.write_parquet(str(directory / "records.parquet"))
        # The casts keep the columns VARCHAR when there are no images.
        connection.sql(
            "SELECT unnest($names::VARCHAR[]) AS image_id, unnest($hashes::VARCHAR[]) AS content_hash",
            params={"names": list(images), "hashes": list(images.values())},
        ).write_parquet(str(directory / "images.parquet"))
        rows = records.filter("trim(question_text) <> ''").select("image_id").distinct().fetchall()
        images_with_question = {image_id for (image_id,) in rows}
        manifest = {
            "definition": snapshot.definition,
            "files": snapshot.files,
            "record_count": records.count("*").fetchall()[0][0],
            "image_count": len(images),
            "images_without_question_count": len(images.keys() - images_with_question),
        }
        # Written last, so that a manifest means the snapshot is complete.
        manifest_path = directory / "manifest.json"
        self._write_whole(manifest_path, json.dumps(manifest, indent=2).encode())
        return manifest_path

    def _directory(self, key: str) -> Path:
        return self._root / "sources" / key

    @staticmethod
    def _write_whole(path: Path, content: bytes) -> None:
        # Renamed into place, so that an interrupted write never leaves a partial file at `path`.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as file:
            file.write(content)
            file.close()
            os.replace(file.name, path)
