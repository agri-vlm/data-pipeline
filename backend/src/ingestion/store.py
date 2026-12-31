"""Stage local source files and persist the console's revision state."""

import fcntl
import hashlib
import os
import shutil
from collections.abc import AsyncIterable
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO
from uuid import UUID

from src.ingestion.archive import IMAGE_SUFFIXES
from src.ingestion.profiler import TABLE_EXTENSIONS
from src.ingestion.schema import Source, Upload


class SourceConflict(Exception):
    """The revision is busy or its current state forbids the operation."""


class SourceStore:
    def __init__(self, data_dir: Path):
        self.staging = data_dir / "staging"
        self._sources = data_dir / "sources" / "registry"

    def acquire(self, name: str, revision: str, *, shared: bool = False) -> TextIO:
        """Keep registration, publication and verification exclusive per revision."""
        folder = self._sources / name
        folder.mkdir(parents=True, exist_ok=True)
        lock = (folder / f"{revision}.lock").open("a")
        try:
            operation = fcntl.LOCK_SH | fcntl.LOCK_NB if shared else fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(lock, operation)
        except BlockingIOError as error:
            lock.close()
            raise SourceConflict("This revision is busy. Refresh its status.") from error
        if os.fstat(lock.fileno()).st_nlink == 0:
            # A concurrent delete unlinked the lock file after we opened it.
            lock.close()
            raise SourceConflict("This revision is busy. Refresh its status.")
        return lock

    async def upload(self, filename: str, chunks: AsyncIterable[bytes]) -> Upload:
        """Give identical retries stable relative paths in the Bronze manifest."""
        if (
            not filename
            or filename.startswith(".")
            or len(filename.encode()) > 255
            or any(char in filename for char in "/\\*?[]")
            or not filename.isprintable()
            or Path(filename).suffix.lower() not in TABLE_EXTENSIONS | IMAGE_SUFFIXES | {".zip"}
        ):
            raise ValueError("Use a plain CSV, Parquet, JSON, JSONL, image or ZIP filename.")
        self.staging.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(filename.encode() + b"\x00")
        with NamedTemporaryFile(dir=self.staging, delete_on_close=False) as temporary:
            async for chunk in chunks:
                temporary.write(chunk)
                digest.update(chunk)
            size = temporary.tell()
            if not size:
                raise ValueError("The upload is empty.")
            temporary.close()
            upload_id = UUID(bytes=digest.digest()[:16])
            folder = self.staging / str(upload_id)
            folder.mkdir(exist_ok=True)
            if folder.is_symlink():
                raise ValueError("Invalid staging directory.")
            Path(temporary.name).replace(folder / filename)
        return Upload(upload_id=upload_id, filename=filename, size=size)

    def resolve_files(self, upload_ids: list[UUID]) -> list[Path]:
        if len(set(upload_ids)) != len(upload_ids):
            raise ValueError("Select each file only once.")
        paths = []
        for upload_id in upload_ids:
            folder = self.staging / str(upload_id)
            files = list(folder.glob("*"))
            if folder.is_symlink() or len(files) != 1 or files[0].is_symlink() or not files[0].is_file():
                raise FileNotFoundError(f"Unknown upload {upload_id}.")
            paths.append(files[0])
        if len({path.name.casefold() for path in paths}) != len(paths):
            raise ValueError("Use a unique filename for each upload in this revision.")
        return paths

    @staticmethod
    def describe_uploads(paths: list[Path]) -> list[Upload]:
        return [
            Upload(upload_id=UUID(path.parent.name), filename=path.name, size=path.stat().st_size) for path in paths
        ]

    def save(self, source: Source) -> Source:
        folder = self._sources / source.name
        folder.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=folder, delete_on_close=False, encoding="utf-8") as temporary:
            temporary.write(source.model_dump_json(indent=2))
            temporary.close()
            Path(temporary.name).replace(folder / f"{source.revision}.json")
        return source

    def find(self, name: str, revision: str) -> Source | None:
        path = self._sources / name / f"{revision}.json"
        if not path.is_file():
            return None
        source = Source.model_validate_json(path.read_bytes())
        if (source.name, source.revision) != (name, revision):
            raise SourceConflict("Use the original spelling of the source name and revision.")
        return source

    def list_sources(self) -> list[Source]:
        sources = []
        for path in sorted(self._sources.glob("*/*.json")):
            try:
                sources.append(Source.model_validate_json(path.read_bytes()))
            except FileNotFoundError:
                # A concurrent delete removed the registry entry after the directory scan.
                continue
        return sources

    def delete(self, source: Source) -> None:
        """Remove the uploads that no other source uses, the registry entry, then the lock file."""
        shared = {
            upload_id for other in self.list_sources() if other.key != source.key for upload_id in other.upload_ids
        }
        for upload_id in set(source.upload_ids) - shared:
            folder = self.staging / str(upload_id)
            if folder.exists():
                shutil.rmtree(folder)
        folder = self._sources / source.name
        (folder / f"{source.revision}.json").unlink()
        (folder / f"{source.revision}.lock").unlink()
