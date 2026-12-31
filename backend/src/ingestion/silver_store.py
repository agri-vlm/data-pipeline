"""Keep completed Silver runs and their publication records under the source revision."""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import UUID

import duckdb

from src.identifiers import generate_uuid7
from src.ingestion.curated_pair import CuratedColumns
from src.ingestion.schema import SilverRequest, SilverResult
from src.ingestion.store import SourceConflict


class SilverStore:
    def __init__(self, root: Path):
        self._root = root

    def save(
        self, key: str, request: SilverRequest, accepted: duckdb.DuckDBPyRelation, quarantine: duckdb.DuckDBPyRelation
    ) -> SilverResult:
        folder = self._root / key
        folder.mkdir(parents=True, exist_ok=True)
        run_id = generate_uuid7()
        with TemporaryDirectory(dir=folder, prefix=".pending-") as temporary:
            pending = Path(temporary)
            accepted.write_parquet(str(pending / "records.parquet"))
            quarantine.write_parquet(str(pending / "quarantine.parquet"))
            with duckdb.connect() as connection:
                rows = connection.read_parquet(str(pending / "records.parquet"))
                rejected = connection.read_parquet(str(pending / "quarantine.parquet"))
                result = SilverResult(
                    **request.model_dump(),
                    source=key,
                    run_id=run_id,
                    created_at=datetime.now(UTC),
                    accepted_count=len(rows),
                    quarantine_count=len(rejected),
                    sample=self._sample(rows),
                    quarantine_sample=self._sample(rejected),
                )
            (pending / "result.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
            pending.rename(folder / str(run_id))
        return result

    @staticmethod
    def _sample(rows: duckdb.DuckDBPyRelation) -> list[dict]:
        return [dict(zip(rows.columns, row, strict=True)) for row in rows.limit(5).fetchall()]

    def list_results(self, key: str) -> list[SilverResult]:
        paths = (self._root / key).glob("[0-9a-f]*/result.json")
        results = [self._load_result(path) for path in paths]
        return sorted(results, key=lambda result: result.created_at, reverse=True)

    @staticmethod
    def _load_result(path: Path) -> SilverResult:
        try:
            return SilverResult.model_validate_json(path.read_bytes())
        except ValueError as error:
            raise SourceConflict(f"The Silver result {path.parent} is not readable. Repair it first.") from error

    def get(self, key: str, run_id: UUID) -> SilverResult:
        path = self._root / key / str(run_id) / "result.json"
        if not path.is_file():
            raise FileNotFoundError("Unknown Silver run for this source.")
        result = SilverResult.model_validate_json(path.read_bytes())
        if result.source != key or result.run_id != run_id:
            raise SourceConflict("Silver run belongs to a different source.")
        return result

    def export_curated(self, result: SilverResult, columns: CuratedColumns, train_only: bool) -> bytes:
        """Project canonical fields into the configured Curated English contract."""
        directory = self._root / result.source / str(result.run_id)
        fields = {
            "pair_id": "qa_id",
            "group_id": "split_group_id",
            "split": "source_split",
            "question_type": "question_category",
            "question_english": "question_text",
            "answer_english": "answer",
            "image_reference": "image_path",
        }
        with duckdb.connect() as connection, NamedTemporaryFile(dir=directory) as output:
            records = connection.read_parquet(str(directory / "records.parquet"))
            if not result.accepted_count:
                raise SourceConflict("No usable rows to publish.")
            if train_only and len(records.filter("source_split IS DISTINCT FROM 'train'")):
                raise SourceConflict("A training-only source must contain only train rows.")
            projection = []
            required = []
            for field, target in columns.model_dump().items():
                if target is None and field == "answer_type":
                    target = "answer_type"
                if target is not None:
                    name = fields.get(field, field)
                    projection.append(duckdb.ColumnExpression(name).alias(target))
                    if field != "answer_type":
                        required.append(name)
            # The transformer converts blank strings to NULL. Report every missing field in one pass.
            counts = records.aggregate(", ".join(f"count({name})" for name in required)).fetchall()[0]
            missing = [name for name, count in zip(required, counts, strict=True) if count < result.accepted_count]
            if missing:
                raise ValueError(f"Complete these fields before publication: {', '.join(missing)}.")
            records.select(*projection).write_parquet(output.name)
            return Path(output.name).read_bytes()

    def record_publication(self, result: SilverResult, dataset_id: str, license: str) -> None:
        folder = self._root / result.source / str(result.run_id)
        result.dataset_id = dataset_id
        result.license = license
        with NamedTemporaryFile("w", dir=folder, delete_on_close=False, encoding="utf-8") as output:
            output.write(result.model_dump_json(indent=2))
            output.close()
            Path(output.name).replace(folder / "result.json")

    def delete(self, key: str) -> None:
        """Remove the whole Silver directory of a source revision, including pending writes."""
        folder = self._root / key
        if folder.exists():
            shutil.rmtree(folder)

    def list_joins(self, target_key: str) -> list[SilverResult]:
        """Return Silver results of other sources that join this source as their metadata source."""
        results = []
        for path in sorted(self._root.glob("*/*/[0-9a-f]*/result.json")):
            try:
                result = self._load_result(path)
            except FileNotFoundError:
                # A concurrent delete removed the result after the directory scan.
                continue
            if result.source != target_key and result.metadata_source == target_key:
                results.append(result)
        return results
