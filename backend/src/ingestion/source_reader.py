"""Reads the tables and images of a declared source."""

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import reduce
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from duckdb import ColumnExpression, ConstantExpression, DuckDBPyConnection, DuckDBPyRelation

from src.ingestion.archive import iter_zip_entries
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
            ValueError: A table or image path escapes root, or an image pattern matches no file.
        """
        root_resolved = self._definition.root.resolve()
        files = {}
        table_paths = [self._resolve_within_root(table.path) for table in self._definition.tables]
        for path in table_paths + self._image_files():
            with path.open("rb") as file:
                files[path.resolve().relative_to(root_resolved).as_posix()] = hashlib.file_digest(
                    file, "sha256"
                ).hexdigest()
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
                with ZipFile(path) as archive:
                    for name, entry in iter_zip_entries(archive, path):
                        yield SourceImage(name, archive.read(entry))
            else:
                yield SourceImage(path.name, path.read_bytes())

    def _read_table(self, table: RecordTable, connection: DuckDBPyConnection) -> DuckDBPyRelation:
        path = self._resolve_within_root(table.path)
        rows = self.open_table(path, connection)
        columns = self._definition.columns
        if missing := sorted(set(columns.values()) - set(rows.columns)):
            raise ValueError(f"missing columns {', '.join(missing)} in {table.path}")

        values = dict.fromkeys(RECORD_FIELDS, ConstantExpression(None))
        values |= {name: ColumnExpression(column) for name, column in columns.items()}
        if table.source_split:
            values["source_split"] = ConstantExpression(table.source_split)
        return rows.select(*(value.cast("VARCHAR").alias(name) for name, value in values.items()))

    @staticmethod
    def open_table(path: Path, connection: DuckDBPyConnection) -> DuckDBPyRelation:
        """Read CSV values as text in both profiling and publication."""
        if path.suffix.lower() == ".parquet":
            return connection.read_parquet(str(path))
        # A fixed dialect preserves quotes that first appear after the sample rows.
        return connection.read_csv(
            str(path), header=True, all_varchar=True, delimiter=",", quotechar='"', escapechar='"'
        )

    def _resolve_within_root(self, path: Path) -> Path:
        root_resolved = self._definition.root.resolve()
        if path.is_absolute():
            raise ValueError(f"path {path} must stay within {self._definition.root}")
        resolved = (root_resolved / path).resolve()
        if not resolved.is_relative_to(root_resolved):
            raise ValueError(f"path {path} escapes root {self._definition.root}")
        return resolved

    def _image_files(self) -> list[Path]:
        root = self._definition.root
        root_resolved = root.resolve()
        files: list[Path] = []
        for pattern in self._definition.images:
            if Path(pattern).is_absolute() or ".." in PurePosixPath(pattern).parts or ".." in Path(pattern).parts:
                raise ValueError(f"image pattern {pattern} must stay within {root}")
            matched: list[Path] = []
            for path in sorted(root.glob(pattern)):
                if not path.is_file() or path.name.startswith("."):
                    continue
                if not path.resolve().is_relative_to(root_resolved):
                    raise ValueError(f"image path {path} escapes root {root}")
                matched.append(path)
            if not matched:
                raise ValueError(f"image pattern {pattern} matches no file under {root}")
            files += matched
        return files

    @staticmethod
    def list_image_ids(paths: list[Path]) -> list[str]:
        """Inspect archive names without decompressing images during profiling."""
        names = []
        for path in paths:
            if path.suffix.lower() == ".zip":
                with ZipFile(path) as archive:
                    names.extend(name for name, _ in iter_zip_entries(archive, path))
            else:
                names.append(path.name)
        return names
