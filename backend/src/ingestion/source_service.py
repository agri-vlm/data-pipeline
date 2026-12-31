"""Register original deliveries independently of table schemas and downstream checks."""

from datetime import datetime
from pathlib import Path
from uuid import UUID
from zipfile import BadZipFile

import duckdb

from src.identifiers import generate_uuid7
from src.ingestion.bronze_store import BronzeStore
from src.ingestion.profiler import TABLE_EXTENSIONS, SourceProfiler
from src.ingestion.schema import Profile, Source, SourceSettings
from src.ingestion.silver import SILVER_FIELDS
from src.ingestion.source_reader import SourceReader
from src.ingestion.store import SourceConflict, SourceStore


class SourceService:
    def __init__(self, store: SourceStore, profiler: SourceProfiler, bronze: BronzeStore):
        self.store = store
        self._profiler = profiler
        self._bronze = bronze

    def profile(self, upload_ids: list[UUID]) -> Profile:
        paths = self.store.resolve_files(upload_ids)
        return self._profile_files(paths, self._count_images(paths))

    @staticmethod
    def _count_images(paths: list[Path]) -> int:
        images = [path for path in paths if path.suffix.lower() not in TABLE_EXTENSIONS]
        return len(SourceReader.list_image_ids(images))

    def _profile_files(self, paths: list[Path], image_count: int) -> Profile:
        tables = [self._profiler.profile(path) for path in paths if path.suffix.lower() in TABLE_EXTENSIONS]
        return Profile(tables=tables, fields=list(SILVER_FIELDS), image_count=image_count)

    def explore(self, name: str, revision: str) -> Profile:
        source = self.get(name, revision)
        if source.status != "INGESTED":
            raise SourceConflict("Ingest the files before exploring Bronze.")
        paths = self._bronze.raw_files(source.key)
        return self._profile_files(list(paths.values()), source.image_count)

    def register(self, name: str, revision: str, settings: SourceSettings) -> Source:
        with self.store.acquire(name, revision):
            existing = self.store.find(name, revision)
            if self._bronze.read_manifest(f"{name}/{revision}") is not None:
                if existing and settings.model_dump() == existing.model_dump(include=set(SourceSettings.model_fields)):
                    return self._recover(existing)
                raise SourceConflict("This revision is already published. Choose a new revision.")
            paths = self.store.resolve_files(settings.upload_ids)
            source = Source(
                name=name,
                revision=revision,
                uploads=self.store.describe_uploads(paths),
                status="READY",
                image_count=self._count_images(paths),
                **settings.model_dump(),
            )
            if source.image_verification:
                if not source.image_count:
                    raise ValueError("Select images to request verification.")
                source.verification_status = "PENDING"
            return self.store.save(source)

    def get(self, name: str, revision: str) -> Source:
        return self._refresh(self._load(name, revision))

    def _load(self, name: str, revision: str) -> Source:
        source = self.store.find(name, revision)
        if source is None:
            raise FileNotFoundError("Unknown source revision.")
        return source

    def list_sources(self) -> list[Source]:
        return [self._refresh(source) for source in self.store.list_sources()]

    def get_run(self, run_id: UUID) -> Source:
        for source in self.store.list_sources():
            if source.run_id == run_id:
                return self._refresh(source)
        raise FileNotFoundError("Unknown ingestion run.")

    def _refresh(self, source: Source) -> Source:
        if source.status != "INGESTING" and source.verification_status != "RUNNING":
            return source
        try:
            with self.store.acquire(source.name, source.revision):
                return self._recover(self._load(source.name, source.revision))
        except SourceConflict:
            return source

    def _recover(self, source: Source) -> Source:
        """Only the lock owner can conclude that a previous writer stopped."""
        if source.status == "INGESTING":
            manifest = self._bronze.read_manifest(source.key)
            if manifest is None:
                source.status = "FAILED"
                source.issues = ["Ingestion stopped before publication. Retry ingestion."]
            else:
                self._mark_published(source, manifest)
            self.store.save(source)
        if source.verification_status == "RUNNING":
            source.verification_status = "FAILED"
            source.verification_issues = ["Verification stopped. Retry the image check."]
            self.store.save(source)
        return source

    @staticmethod
    def _mark_published(source: Source, manifest: dict) -> None:
        source.status = "INGESTED"
        source.image_count = manifest["image_count"]
        source.ingested_at = datetime.fromisoformat(manifest["ingested_at"])

    def run(self, name: str, revision: str) -> Source:
        with self.store.acquire(name, revision):
            source = self._recover(self._load(name, revision))
            if source.status == "INGESTED":
                self._bronze.raw_files(source.key)
            else:
                source.status = "INGESTING"
                source.run_id = source.run_id or generate_uuid7()
                source.issues = []
                self.store.save(source)
                try:
                    paths = self.store.resolve_files(source.upload_ids)
                    provenance = source.model_dump(
                        mode="json",
                        include={
                            "name",
                            "revision",
                            "source_type",
                            "license",
                            "provenance",
                            "train_only",
                            "image_source",
                            "upload_ids",
                            "run_id",
                        },
                    )
                    manifest = self._bronze.publish_raw(source.key, paths, provenance)
                except (ValueError, OSError, BadZipFile, duckdb.Error) as error:
                    source.status = "FAILED"
                    source.issues = [str(error)]
                    return self.store.save(source)
                self._mark_published(source, manifest)
                self.store.save(source)
            if source.verification_status == "PENDING":
                return self._verify(source)
            return source

    def verify(self, name: str, revision: str) -> Source:
        with self.store.acquire(name, revision):
            source = self._recover(self._load(name, revision))
            if source.status != "INGESTED" or not source.image_count:
                raise SourceConflict("Verify a published revision with images.")
            return self._verify(source)

    def _verify(self, source: Source) -> Source:
        source.verification_status = "RUNNING"
        source.verification_issues = []
        self.store.save(source)
        try:
            self._bronze.verify_images(source.key)
            source.verification_status = "VERIFIED"
        except (ValueError, OSError, BadZipFile, duckdb.Error) as error:
            source.verification_status = "FAILED"
            source.verification_issues = [str(error)]
        return self.store.save(source)

    def get_manifest(self, name: str, revision: str) -> dict:
        manifest = self._bronze.read_manifest(f"{name}/{revision}")
        if manifest is None:
            raise FileNotFoundError("No Bronze manifest for this revision.")
        return manifest
