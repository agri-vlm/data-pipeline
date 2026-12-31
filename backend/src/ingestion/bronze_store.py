"""Bronze storage: original images by content hash, and one immutable snapshot per source revision."""

import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from zipfile import ZipFile

import duckdb

from src.file_lock import hold_lock
from src.ingestion.archive import IMAGE_SUFFIXES, iter_zip_entries
from src.validation.rules import image_media_type

_SHA256_PATTERN = re.compile(r"[a-f0-9]{64}")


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

    def lock(self, *, exclusive: bool = False):
        """Coordinate Bronze writers through one lock file at the root."""
        return hold_lock(self._root / ".lock", exclusive=exclusive)

    def delete(self, key: str) -> None:
        """Remove one revision snapshot and sweep images no other snapshot references.

        Reads the image hashes of every other snapshot first. If any is unreadable,
        nothing is deleted. Removes `manifest.json` first so an interrupted delete
        leaves the revision visibly incomplete rather than silently corrupt.
        """
        directory = self._directory(key)
        if directory.is_symlink():
            raise ValueError(f"Unsafe source key {key!r}.")
        # Collect image hashes referenced by all other snapshots before deleting anything.
        referenced_hashes: set[str] = set()
        sources_root = self._root / "sources"
        for images_path in sorted(sources_root.glob("*/*/images.parquet")):
            if images_path.parent == directory:
                continue
            with duckdb.connect() as connection:
                rows = connection.read_parquet(str(images_path)).fetchall()
            referenced_hashes.update(digest for _, digest in rows if digest)
        manifest_path = directory / "manifest.json"
        manifest_path.unlink(missing_ok=True)
        if directory.exists():
            shutil.rmtree(directory)
        self._sweep_images(referenced_hashes)

    def _sweep_images(self, referenced_hashes: set[str]) -> None:
        for shard in (self._root / "images").glob("[0-9a-f][0-9a-f]"):
            # A linked folder can hold files that Bronze does not own.
            if shard.is_symlink() or not shard.is_dir():
                continue
            for image_path in shard.iterdir():
                if re.fullmatch("[0-9a-f]{64}", image_path.name) and image_path.name not in referenced_hashes:
                    image_path.unlink()
            if not any(shard.iterdir()):
                shard.rmdir()

    def find_snapshot(self, snapshot: Snapshot) -> Path | None:
        """Looks up a complete snapshot of the same revision.

        Args:
            snapshot: Identity of the revision and its current inputs.

        Returns:
            Path of the stored manifest, or `None` if the revision is not stored yet.

        Raises:
            ValueError: The revision is stored with a different definition or different files.
        """
        manifest = self.read_manifest(snapshot.key)
        if manifest is None:
            return None
        if (manifest.get("definition"), manifest["files"]) != (snapshot.definition, snapshot.files):
            raise ValueError(f"{snapshot.key} is already stored with different inputs; use a new revision")
        return self._directory(snapshot.key) / "manifest.json"

    def read_manifest(self, key: str) -> dict | None:
        path = self._directory(key) / "manifest.json"
        return json.loads(path.read_bytes()) if path.is_file() else None

    def verify_images(self, key: str) -> None:
        """Check the published references and file integrity without changing Bronze."""
        manifest = self.read_manifest(key)
        if not manifest or not manifest["image_count"]:
            raise ValueError("No published images to verify.")
        directory = self._directory(key)
        if "provenance" in manifest:
            self.raw_files(key)
        records_path = directory / "records.parquet"
        with duckdb.connect() as connection:
            images = self.load_images(key, connection)
            references = (
                connection.read_parquet(str(records_path)).select("image_id").distinct().fetchall()
                if records_path.is_file()
                else []
            )
        if len(images) != manifest["image_count"] or any(name not in images for (name,) in references):
            raise ValueError("The image index does not match the published records and manifest.")
        for name, digest in images.items():
            if not digest or not _SHA256_PATTERN.fullmatch(digest):
                raise ValueError(f"Invalid image hash for {name}.")
            path = self._root / "images" / digest[:2] / digest
            if not image_media_type(path):
                raise ValueError(f"Missing file or unsupported image header for {name}.")
            with path.open("rb") as image:
                if hashlib.file_digest(image, "sha256").hexdigest() != digest:
                    raise ValueError(f"Image hash mismatch for {name}.")

    def publish_raw(self, key: str, paths: list[Path], provenance: dict) -> dict:
        """Store unmodified staged files, index raw images, and commit an immutable manifest."""
        with self.lock():
            return self._publish_raw_locked(key, paths, provenance)

    def _publish_raw_locked(self, key: str, paths: list[Path], provenance: dict) -> dict:
        if not paths:
            raise ValueError("At least one file is required.")
        directory = self._directory(key)
        files, sizes = self._hash_staged_files(paths)

        existing = self.read_manifest(key)
        if existing is not None:
            if (existing.get("files"), existing.get("sizes"), existing.get("provenance")) != (
                files,
                sizes,
                provenance,
            ):
                raise ValueError(f"{key} is already stored with different inputs; use a new revision")
            self.raw_files(key)
            return existing

        raw_dir = directory / "raw"
        if raw_dir.is_symlink():
            raise ValueError("Unsafe raw directory.")
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_root = raw_dir.resolve()
        for path in paths:
            target = raw_dir / path.name
            if target.is_symlink() or not target.resolve().is_relative_to(raw_root):
                raise ValueError(f"Unsafe target path for {path.name}.")
            shutil.copyfile(path, target)

        images = self._index_raw_images([raw_dir / path.name for path in paths])
        with duckdb.connect() as connection:
            self._write_images_index(directory, images, connection)

        manifest = {
            "files": files,
            "sizes": sizes,
            "image_count": len(images),
            "ingested_at": datetime.now(UTC).isoformat(),
            "provenance": provenance,
        }
        # Written last, so that a manifest means the snapshot is complete.
        self._write_whole(directory / "manifest.json", json.dumps(manifest, indent=2).encode())
        return manifest

    def raw_files(self, key: str) -> dict[str, Path]:
        """Return published raw file paths after verifying their integrity against the manifest."""
        manifest = self.read_manifest(key)
        if manifest is None:
            raise ValueError(f"raw source {key} is not in Bronze")
        files = manifest.get("files")
        if not isinstance(files, dict) or not files:
            raise ValueError(f"raw source {key} has no files in manifest")
        sizes = manifest.get("sizes")
        raw_dir = self._directory(key) / "raw"
        if raw_dir.is_symlink() or not raw_dir.is_dir():
            raise ValueError(f"Missing raw directory for {key}.")
        raw_root = raw_dir.resolve()

        verified: dict[str, Path] = {}
        for filename, expected_hash in files.items():
            self._validate_filename(filename)
            if not isinstance(expected_hash, str) or not _SHA256_PATTERN.fullmatch(expected_hash):
                raise ValueError(f"Invalid hash for {filename}.")
            path = raw_dir / filename
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Missing or unsafe raw file {filename}.")
            if not path.resolve().is_relative_to(raw_root):
                raise ValueError(f"Raw file {filename} escapes Bronze directory.")
            if isinstance(sizes, dict) and filename in sizes and path.stat().st_size != sizes[filename]:
                raise ValueError(f"Raw file size mismatch for {filename}.")
            with path.open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != expected_hash:
                    raise ValueError(f"Raw file hash mismatch for {filename}.")
            verified[filename] = path
        return verified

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
        self._write_images_index(directory, images, connection)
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
        key_path = PurePosixPath(key.replace("\\", "/"))
        if (
            not key
            or PureWindowsPath(key).anchor
            or key_path.is_absolute()
            or ".." in key_path.parts
            or "." in key_path.parts
        ):
            raise ValueError(f"Unsafe source key {key!r}.")
        sources_root = (self._root / "sources").resolve()
        directory = (sources_root / key_path).resolve()
        if not directory.is_relative_to(sources_root) or directory == sources_root:
            raise ValueError(f"Unsafe source key {key!r}.")
        return self._root / "sources" / key_path

    def _hash_staged_files(self, paths: list[Path]) -> tuple[dict[str, str], dict[str, int]]:
        files: dict[str, str] = {}
        sizes: dict[str, int] = {}
        for path in paths:
            self._validate_filename(path.name)
            if path.is_symlink():
                raise ValueError(f"Symlink is not allowed: {path.name}.")
            if not path.is_file():
                raise ValueError(f"Missing file: {path}.")
            if path.name in files:
                raise ValueError(f"Duplicate filename: {path.name}.")
            with path.open("rb") as file:
                files[path.name] = hashlib.file_digest(file, "sha256").hexdigest()
            sizes[path.name] = path.stat().st_size
        return files, sizes

    def _index_raw_images(self, paths: list[Path]) -> dict[str, str]:
        images: dict[str, str] = {}
        for path in paths:
            suffix = path.suffix.lower()
            if suffix == ".zip":
                with ZipFile(path) as archive:
                    for name, entry in iter_zip_entries(archive, path):
                        if name in images:
                            raise ValueError(f"Duplicate image filename: {name}.")
                        images[name] = self.store_image(archive.read(entry))
            elif suffix in IMAGE_SUFFIXES:
                if path.name in images:
                    raise ValueError(f"Duplicate image filename: {path.name}.")
                images[path.name] = self.store_image(path.read_bytes())
        return images

    @staticmethod
    def _validate_filename(filename: str) -> None:
        if not filename or filename in {".", ".."} or "/" in filename or "\\" in filename:
            raise ValueError(f"Unsafe filename {filename!r}.")

    @staticmethod
    def _write_images_index(directory: Path, images: dict[str, str], connection: duckdb.DuckDBPyConnection) -> None:
        # The casts keep the columns VARCHAR when there are no images.
        connection.sql(
            "SELECT unnest($names::VARCHAR[]) AS image_id, unnest($hashes::VARCHAR[]) AS content_hash",
            params={"names": list(images), "hashes": list(images.values())},
        ).write_parquet(str(directory / "images.parquet"))

    @staticmethod
    def _write_whole(path: Path, content: bytes) -> None:
        # Renamed into place, so that an interrupted write never leaves a partial file at `path`.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as file:
            file.write(content)
            file.close()
            os.replace(file.name, path)
