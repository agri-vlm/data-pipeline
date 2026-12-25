"""Reads the tables and images of a declared source."""

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import reduce
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from duckdb import ColumnExpression, ConstantExpression, DuckDBPyConnection, DuckDBPyRelation

from src.ingestion.bronze_store import RECORD_FIELDS, Snapshot
from src.ingestion.source_definition import RecordTable, SourceDefinition, dump_source_definition


@dataclass(frozen=True, slots=True)
class SourceImage:
    """One image file of a source."""

    image_id: str
    content: bytes = field(repr=False)


class SourceReader:
    """Reads one declared source."""

    def __init__(self, definition: SourceDefinition) -> None:
        self._definition = definition

    def snapshot(self) -> Snapshot:
        """Identifies the revision by its definition and by the content of its files.

        Raises:
            ValueError: An image pattern matches no file.
        """
        root = self._definition.root
        files = {}
        for path in [root / table.path for table in self._definition.tables] + self._image_files():
            with path.open("rb") as file:
                files[path.relative_to(root).as_posix()] = hashlib.file_digest(file, "sha256").hexdigest()
        return Snapshot(self._definition.key, dump_source_definition(self._definition), files)

    def read_records(self, connection: DuckDBPyConnection) -> DuckDBPyRelation:
        """Unites the tables into rows with the `RawRecord` columns, all as text.

        Args:
            connection: Connection that owns the returned relation.

        Returns:
            One row for each row of each table.

        Raises:
            ValueError: A table lacks a declared column, or a required value is blank.
        """
        records = reduce(
            DuckDBPyRelation.union, [self._read_table(table, connection) for table in self._definition.tables]
        )
        for name in self._definition.required_values:
            if blank_count := len(records.filter(f"coalesce(trim({name}), '') = ''").select(name)):
                raise ValueError(f"{blank_count} rows of {self._definition.name} have no {name}")
        return records

    def iter_images(self) -> Iterator[SourceImage]:
        """Yields the images of the source one at a time, from folders and zip files.

        Raises:
            ValueError: An image pattern matches no file.
            zipfile.BadZipFile: A zip file cannot be read.
        """
        for path in self._image_files():
            if path.suffix.lower() == ".zip":
                yield from self._iter_zip(path)
            else:
                yield SourceImage(path.name, path.read_bytes())

    def _read_table(self, table: RecordTable, connection: DuckDBPyConnection) -> DuckDBPyRelation:
        path = self._definition.root / table.path
        if path.suffix.lower() == ".parquet":
            rows = connection.read_parquet(str(path))
        else:
            # The dialect is fixed because DuckDB guesses it from the first rows and misses quotes that appear later.
            rows = connection.read_csv(
                str(path), header=True, all_varchar=True, delimiter=",", quotechar='"', escapechar='"'
            )
        columns = self._definition.columns
        if missing := sorted(set(columns.values()) - set(rows.columns)):
            raise ValueError(f"missing columns {', '.join(missing)} in {table.path}")

        values = dict.fromkeys(RECORD_FIELDS, ConstantExpression(None))
        values |= {name: ColumnExpression(column) for name, column in columns.items()}
        if table.source_split:
            values["source_split"] = ConstantExpression(table.source_split)
        return rows.select(*(value.cast("VARCHAR").alias(name) for name, value in values.items()))

    def _image_files(self) -> list[Path]:
        root = self._definition.root
        files = []
        for pattern in self._definition.images:
            matched = sorted(path for path in root.glob(pattern) if path.is_file() and not path.name.startswith("."))
            if not matched:
                raise ValueError(f"image pattern {pattern} matches no file under {root}")
            files += matched
        return files

    @staticmethod
    def _iter_zip(path: Path) -> Iterator[SourceImage]:
        with ZipFile(path) as archive:
            for entry in archive.infolist():
                name = PurePosixPath(entry.filename).name
                if not entry.is_dir() and not name.startswith("."):
                    yield SourceImage(name, archive.read(entry))
