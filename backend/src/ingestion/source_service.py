"""Register original deliveries independently of table schemas and downstream checks."""

from datetime import datetime
from pathlib import Path
from uuid import UUID
from zipfile import BadZipFile, ZipFile

import duckdb

from src.datasets.store import DatasetStore
from src.identifiers import generate_uuid7
from src.ingestion.archive import iter_zip_entries
from src.ingestion.bronze_store import BronzeStore
from src.ingestion.profiler import TABLE_EXTENSIONS, SourceProfiler
from src.ingestion.schema import DeletedSource, Profile, Source, SourceSettings
from src.ingestion.silver import SILVER_FIELDS
from src.ingestion.silver_store import SilverStore
from src.ingestion.store import SourceConflict, SourceStore


class SourceService:
    def __init__(
        self,
        store: SourceStore,
        profiler: SourceProfiler,
        bronze: BronzeStore,
        silver: SilverStore,
        datasets: DatasetStore,
    ):
        self.store = store
        self._profiler = profiler
        self._bronze = bronze
        self._silver = silver
        self._datasets = datasets

    def profile(self, upload_ids: list[UUID]) -> Profile:
        paths = self.store.resolve_files(upload_ids)
        return self._profile_files(paths, self._count_images(paths))

    @staticmethod
    def _count_images(paths: list[Path]) -> int:
        images = [path for path in paths if path.suffix.lower() not in TABLE_EXTENSIONS]
        count = 0
        for path in images:
            if path.suffix.lower() == ".zip":
                with ZipFile(path) as archive:
                    count += sum(1 for _ in iter_zip_entries(archive, path))
            else:
                count += 1
        return count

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
                if existing is None:
                    raise SourceConflict("This revision is already published. Choose a new revision.")
                structural_fields = {"upload_ids", "source_type", "image_source", "train_only", "image_verification"}
                changed = {field for field in structural_fields if getattr(settings, field) != getattr(existing, field)}
                if changed:
                    raise SourceConflict("This revision is already published. Choose a new revision.")
                # Only the descriptive metadata can change on a published revision.
                # The Bronze manifest stays immutable as ingestion evidence.
                existing.license = settings.license
                existing.provenance = settings.provenance
                existing.notes = settings.notes
                self.store.save(existing)
                return self._recover(existing)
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

    def delete(self, name: str, revision: str) -> DeletedSource:
        """Delete a revision and its files when no dataset, join or image reference uses it."""
        # The lock creates a file, so an unknown revision must fail first.
        self._load(name, revision)
        try:
            with self.store.acquire(name, revision), self._bronze.lock(exclusive=True):
                source = self._load(name, revision)
                self._check_references(source)
                silver_run_ids = [result.run_id for result in self._silver.list_results(source.key)]
                # An interrupted delete then recovers to INGESTED or FAILED, and the operator can retry it.
                source.status = "INGESTING"
                self.store.save(source)
                # A retry can find the manifest gone but the files still there.
                self._bronze.delete(source.key)
                self._silver.delete(source.key)
                self.store.delete(source)
        except BlockingIOError as error:
            raise SourceConflict("Bronze storage is busy. Try again.") from error
        return DeletedSource(name=name, revision=revision, silver_run_ids=silver_run_ids)

    def _check_references(self, source: Source) -> None:
        key = source.key
        for result in self._silver.list_results(key):
            if result.dataset_id and self._datasets.has_dataset(result.dataset_id):
                label = self._datasets.load_name(result.dataset_id) or key
                raise SourceConflict(
                    f"Cannot delete {key}. Published datasets use it: {label} ({result.dataset_id}). "
                    "Delete these datasets first."
                )
        for result in self._silver.list_joins(key):
            raise SourceConflict(
                f"Cannot delete {key}. Silver results of other sources join it: "
                f"{result.source} ({result.run_id}). Delete these sources first."
            )
        for other in self.store.list_sources():
            if other.key != key and other.image_source == key:
                raise SourceConflict(
                    f"Cannot delete {key}. Other sources reference its images: {other.key}. Delete these sources first."
                )
        manifest = self._bronze.read_manifest(key)
        if manifest is not None and "provenance" not in manifest:
            raise SourceConflict(f"Cannot delete {key}. This Bronze snapshot is not a console raw source.")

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
                            "notes",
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
