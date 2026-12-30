"""Profiles raw source tables independently."""

import re
from pathlib import Path

import duckdb
from duckdb import ColumnExpression, ConstantExpression, DuckDBPyConnection, DuckDBPyRelation, FunctionExpression
from pydantic import BaseModel

from src.ingestion.silver import SILVER_FIELDS
from src.ingestion.source_reader import SourceReader

TABLE_EXTENSIONS = {".csv", ".parquet", ".json", ".jsonl"}

_SAMPLE_LIMIT = 5
_OPTIONAL_WARNING_FIELDS = ("crop", "disease", "category", "severity")
_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "qa_id": ("qa_id", "qaid", "pair_id", "question_id", "id"),
    "image_id": ("image_id", "imageid", "img_id", "file", "filename", "file_name", "image", "image_name"),
    "image_path": ("image_path", "imagepath", "img_path", "path", "file_path", "filepath"),
    "crop": ("crop", "plant", "plant_name", "crop_name", "species", "host"),
    "disease": ("disease", "disease_name", "illness", "condition", "label", "diagnosis"),
    "category": ("category", "disease_category", "class", "type"),
    "severity": ("severity", "severity_level", "stage"),
    "question_text": ("question_text", "question", "query", "prompt"),
    "answer": ("answer", "answer_text", "response", "ground_truth"),
    "answer_type": ("answer_type", "ans_type"),
    "question_category": ("question_category", "question_type", "q_type", "qtype"),
    "cognitive_level": ("cognitive_level", "bloom_level"),
    "dataset_source": ("dataset_source", "source", "dataset"),
    "source_split": ("source_split", "split", "partition"),
    "group_key": ("group_key", "leaf_id", "leafid", "group_id", "group", "plant_id"),
    "capture_setting": ("capture_setting", "setting", "environment", "background"),
    "captured_at": ("captured_at", "capture_date", "taken_at", "taken", "timestamp", "date"),
}


class ColumnProfile(BaseModel):
    """Summary statistics for one column in a source table."""

    name: str
    type: str
    null_count: int
    distinct_count: int


class SourceProfile(BaseModel):
    """A single file can fail to parse without hiding other tables."""

    filename: str
    row_count: int | None = None
    columns: list[ColumnProfile] = []
    sample: list[dict[str, str | None]] = []
    suggestions: dict[str, str] = {}
    warnings: list[str] = []
    error: str | None = None


class SourceProfiler:
    """Inspect one file independently of the other files in the delivery."""

    def profile(self, path: Path) -> SourceProfile:
        with duckdb.connect() as connection:
            try:
                rows = self.open_table(path, connection)
                count = rows.count("*").fetchall()[0][0]
                suggestions = self._suggest_mappings(rows.columns)
                return SourceProfile(
                    filename=path.name,
                    row_count=count,
                    columns=self._profile_columns(rows, count),
                    sample=self._sample_rows(rows),
                    suggestions=suggestions,
                    warnings=self._collect_warnings(rows, suggestions),
                )
            except duckdb.Error:
                return SourceProfile(filename=path.name, error="Cannot read this table. Check the file format.")

    @staticmethod
    def open_table(path: Path, connection: DuckDBPyConnection) -> DuckDBPyRelation:
        if path.suffix.lower() in {".json", ".jsonl"}:
            return connection.read_json(str(path))
        return SourceReader.open_table(path, connection)

    @staticmethod
    def _profile_columns(relation: DuckDBPyRelation, row_count: int) -> list[ColumnProfile]:
        profiles: list[ColumnProfile] = []
        for name, column_type in zip(relation.columns, relation.types, strict=True):
            column = ColumnExpression(name)
            non_null_relation = relation.filter(column.isnotnull())
            non_null_count = int(non_null_relation.count("*").fetchall()[0][0])
            distinct_count = int(non_null_relation.select(column).distinct().count("*").fetchall()[0][0])
            profiles.append(
                ColumnProfile(
                    name=name,
                    type=str(column_type),
                    null_count=row_count - non_null_count,
                    distinct_count=distinct_count,
                )
            )
        return profiles

    @staticmethod
    def _sample_rows(relation: DuckDBPyRelation) -> list[dict[str, str | None]]:
        column_names = list(relation.columns)
        projected = relation.select(*(ColumnExpression(name).cast("VARCHAR").alias(name) for name in column_names))
        rows = projected.limit(_SAMPLE_LIMIT).fetchall()
        return [dict(zip(column_names, row, strict=True)) for row in rows]

    @classmethod
    def _suggest_mappings(cls, columns: list[str]) -> dict[str, str]:
        normalized_to_original: dict[str, str] = {}
        for column in columns:
            normalized = cls._normalize_name(column)
            normalized_to_original.setdefault(normalized, column)

        suggestions: dict[str, str] = {}
        used_columns: set[str] = set()

        for record_field in SILVER_FIELDS:
            if record_field in normalized_to_original:
                original = normalized_to_original[record_field]
                suggestions[record_field] = original
                used_columns.add(original)

        for record_field in SILVER_FIELDS:
            if record_field in suggestions:
                continue
            for alias in _FIELD_ALIASES.get(record_field, ()):
                original = normalized_to_original.get(alias)
                if original is not None and original not in used_columns:
                    suggestions[record_field] = original
                    used_columns.add(original)
                    break

        return suggestions

    @staticmethod
    def _normalize_name(name: str) -> str:
        return re.sub(r"[\s\-]+", "_", name.strip().lower())

    @staticmethod
    def _collect_warnings(relation: DuckDBPyRelation, suggestions: dict[str, str]) -> list[str]:
        warnings: list[str] = []

        if qa_column := suggestions.get("qa_id"):
            column = ColumnExpression(qa_column)
            trimmed = FunctionExpression("trim", column.cast("VARCHAR"))
            nonblank = relation.filter(column.isnotnull() & (trimmed != ConstantExpression("")))
            total_nonblank = int(nonblank.count("*").fetchall()[0][0])
            distinct_nonblank = int(nonblank.select(trimmed).distinct().count("*").fetchall()[0][0])
            duplicate_count = total_nonblank - distinct_nonblank
            if duplicate_count > 0:
                warnings.append(
                    f"Duplicate nonblank qa_id values in column '{qa_column}': {duplicate_count} duplicate rows"
                )

        for field_name in _OPTIONAL_WARNING_FIELDS:
            column_name = suggestions.get(field_name)
            if column_name is None:
                warnings.append(f"Optional field '{field_name}' has no matching column")
                continue
            column = ColumnExpression(column_name)
            trimmed = FunctionExpression("trim", column.cast("VARCHAR"))
            blank_count = int(
                relation.filter(column.isnull() | (trimmed == ConstantExpression(""))).count("*").fetchall()[0][0]
            )
            if blank_count > 0:
                warnings.append(
                    f"Optional field '{field_name}' (column '{column_name}') has {blank_count} blank or null values"
                )

        return warnings
