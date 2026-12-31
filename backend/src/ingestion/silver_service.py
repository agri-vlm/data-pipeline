"""Run mappings against published files and publish eligible English pairs."""

from contextlib import ExitStack
from pathlib import Path

import duckdb

from src.datasets.schema import DatasetSummary
from src.datasets.service import DatasetService
from src.ingestion.bronze_store import BronzeStore
from src.ingestion.profiler import TABLE_EXTENSIONS, SourceProfiler
from src.ingestion.schema import CurationRequest, SilverRequest, SilverResult, Source
from src.ingestion.silver import SilverTransformer
from src.ingestion.silver_store import SilverStore
from src.ingestion.store import SourceConflict, SourceStore


class SilverService:
    def __init__(
        self,
        sources: SourceStore,
        bronze: BronzeStore,
        transformer: SilverTransformer,
        silver: SilverStore,
        datasets: DatasetService,
    ):
        self._sources = sources
        self._bronze = bronze
        self._transformer = transformer
        self._silver = silver
        self._datasets = datasets

    def transform(self, name: str, revision: str, request: SilverRequest) -> SilverResult:
        key = f"{name}/{revision}"
        with ExitStack() as stack:
            stack.enter_context(self._sources.acquire(name, revision))
            connection = stack.enter_context(duckdb.connect())
            self._get_published(key)
            files = self._bronze.raw_files(key)
            qa = self._read_table(files, request.table, connection)
            metadata = None
            if request.metadata_table is not None:
                metadata_source = request.metadata_source or key
                if metadata_source != key:
                    self._get_published(metadata_source)
                    # Hold a shared lock on the metadata source until the save returns,
                    # because DuckDB reads the Parquet files lazily.
                    metadata_name, metadata_revision = metadata_source.split("/")
                    stack.enter_context(self._sources.acquire(metadata_name, metadata_revision, shared=True))
                    files = self._bronze.raw_files(metadata_source)
                elif request.metadata_table == request.table:
                    raise ValueError("Choose a separate metadata table.")
                metadata = self._read_table(files, request.metadata_table, connection)
            accepted, rejected = self._transformer.transform(
                qa,
                request.columns,
                metadata,
                request.metadata_columns,
                qa_key=request.qa_key,
                metadata_key=request.metadata_key,
            )
            return self._silver.save(key, request, accepted, rejected)

    def _get_published(self, key: str) -> Source:
        name, revision = key.split("/")
        source = self._sources.find(name, revision)
        if source is None:
            raise FileNotFoundError(f"Unknown source revision {key}.")
        if source.status != "INGESTED":
            raise SourceConflict(f"Ingest {key} to Bronze first.")
        return source

    @staticmethod
    def _read_table(files: dict[str, Path], filename: str, connection: duckdb.DuckDBPyConnection):
        path = files.get(filename)
        if path is None or path.suffix.lower() not in TABLE_EXTENSIONS:
            raise ValueError("Choose a published table from this revision.")
        return SourceProfiler.open_table(path, connection)

    def _clear_stale_publication(self, result: SilverResult) -> SilverResult:
        """Clear the publication record when a concurrent delete removed the curated dataset."""
        if result.dataset_id and not self._datasets.store.has_dataset(result.dataset_id):
            result.dataset_id = None
            result.license = None
        return result

    def list_results(self, name: str, revision: str) -> list[SilverResult]:
        return [self._clear_stale_publication(result) for result in self._silver.list_results(f"{name}/{revision}")]

    def curate(self, name: str, revision: str, request: CurationRequest) -> DatasetSummary:
        with self._sources.acquire(name, revision):
            source = self._get_published(f"{name}/{revision}")
            result = self._clear_stale_publication(self._silver.get(source.key, request.run_id))
            if request.license.casefold() in {"unknown", "not clear", "unspecified"}:
                raise ValueError("Supply the licence that permits this use.")
            if result.license and result.license != request.license:
                raise SourceConflict("This result was published under a different licence.")
            train_only = source.train_only
            if result.metadata_source and result.metadata_source != source.key:
                metadata = self._get_published(result.metadata_source)
                train_only = train_only or metadata.train_only
            data = self._silver.export_curated(result, self._datasets.store.columns, train_only)
            dataset = self._datasets.import_dataset(data, source.key)
            self._silver.record_publication(result, dataset.dataset_id, request.license)
            return dataset
