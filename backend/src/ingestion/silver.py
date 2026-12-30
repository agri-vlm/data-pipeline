"""Silver transformation: map, normalize, join metadata, and split usable vs quarantine rows."""

import duckdb
from duckdb import ColumnExpression, ConstantExpression, DuckDBPyRelation, FunctionExpression

from src.ingestion.bronze_store import RECORD_FIELDS
from src.ingestion.curated_pair import ANSWER_TYPES

SILVER_FIELDS = (*RECORD_FIELDS, "split_group_id")
_REQUIRED_QA_FIELDS = ("question_text", "answer")


class SilverTransformer:
    """Transforms a raw QA relation and optional metadata relation into usable and quarantine relations."""

    def transform(
        self,
        qa: DuckDBPyRelation,
        columns: dict[str, str],
        metadata: DuckDBPyRelation | None,
        metadata_columns: dict[str, str],
        *,
        qa_key: str | None = None,
        metadata_key: str | None = None,
    ) -> tuple[DuckDBPyRelation, DuckDBPyRelation]:
        """Normalizes mapped columns, joins optional metadata, and splits usable and quarantine rows.

        Args:
            qa: Source QA relation.
            columns: Mapping from canonical Silver field name to QA source column name.
            metadata: Optional metadata table.
            metadata_columns: Mapping from canonical Silver field name to metadata source column name.
            qa_key: Original QA join column. Defaults to the mapped image ID.
            metadata_key: Original metadata join column. Defaults to the mapped image ID.

        Returns:
            A `(usable, quarantine)` tuple of DuckDB relations on the same connection.

        Raises:
            ValueError: A mapping is invalid, missing a required field, or references an unknown source column.
        """
        if metadata is not None and qa_key is None and metadata_key is None:
            qa_key = columns.get("image_id")
            metadata_key = metadata_columns.get("image_id")
        self._validate_mappings(qa, columns, metadata, metadata_columns, qa_key, metadata_key)
        qa_normalized = self._normalize_qa(qa, columns, qa_key)
        if metadata is not None and metadata_key is not None:
            qa_normalized = self._join_metadata(qa_normalized, metadata, metadata_columns, metadata_key)
        classified = self._classify(qa_normalized, columns, metadata_columns)

        usable_columns = ", ".join((*SILVER_FIELDS, "source_row"))
        quarantine_columns = ", ".join((*SILVER_FIELDS, "source_row", "reason"))
        usable = classified.query(
            "silver_classified",
            f"SELECT {usable_columns} FROM silver_classified WHERE reason = '' ORDER BY source_row",
        )
        quarantine = classified.query(
            "silver_classified",
            f"SELECT {quarantine_columns} FROM silver_classified WHERE reason <> '' ORDER BY source_row",
        )
        return usable, quarantine

    @staticmethod
    def _validate_mappings(
        qa: DuckDBPyRelation,
        columns: dict[str, str],
        metadata: DuckDBPyRelation | None,
        metadata_columns: dict[str, str],
        qa_key: str | None,
        metadata_key: str | None,
    ) -> None:
        valid_fields = set(SILVER_FIELDS)
        if unknown := sorted(set(columns) - valid_fields):
            raise ValueError(f"Unknown canonical QA fields: {', '.join(unknown)}")
        for required_field in _REQUIRED_QA_FIELDS:
            if not columns.get(required_field):
                raise ValueError(f"QA mapping must include '{required_field}'")
        if missing_qa := sorted(set(columns.values()) - set(qa.columns)):
            raise ValueError(f"Missing QA source columns: {', '.join(missing_qa)}")

        if metadata is None:
            if qa_key is not None or metadata_key is not None:
                raise ValueError("Join columns require a metadata table.")
            if metadata_columns:
                raise ValueError("metadata_columns requires a metadata relation")
            return

        if unknown_meta := sorted(set(metadata_columns) - valid_fields):
            raise ValueError(f"Unknown canonical metadata fields: {', '.join(unknown_meta)}")
        if not qa_key or not metadata_key:
            raise ValueError("Choose both join columns or map image_id in both tables.")
        if qa_key not in qa.columns:
            raise ValueError(f"Missing QA join column: {qa_key}")
        if metadata_key not in metadata.columns:
            raise ValueError(f"Missing metadata join column: {metadata_key}")
        if missing_meta := sorted(set(metadata_columns.values()) - set(metadata.columns)):
            raise ValueError(f"Missing metadata source columns: {', '.join(missing_meta)}")

    @staticmethod
    def _normalize_qa(qa: DuckDBPyRelation, columns: dict[str, str], qa_key: str | None) -> DuckDBPyRelation:
        expressions = [
            SilverTransformer._trimmed_text(columns[field]).alias(field)
            if field in columns
            else ConstantExpression(None).cast("VARCHAR").alias(field)
            for field in SILVER_FIELDS
        ]
        if qa_key is not None:
            expressions.append(SilverTransformer._trimmed_text(qa_key).alias("_qa_key"))
        projected = qa.select(*expressions)
        return projected.query("qa_projected", "SELECT *, row_number() OVER () AS source_row FROM qa_projected")

    @staticmethod
    def _join_metadata(
        qa_normalized: DuckDBPyRelation,
        metadata: DuckDBPyRelation,
        metadata_columns: dict[str, str],
        metadata_key: str,
    ) -> DuckDBPyRelation:
        meta_fields = [field for field in SILVER_FIELDS if field in metadata_columns]
        meta_expressions = [SilverTransformer._trimmed_text(metadata_key).alias("_metadata_key")]
        meta_expressions.extend(
            SilverTransformer._trimmed_text(metadata_columns[field]).alias(f"_meta_{field}") for field in meta_fields
        )
        meta_projected = metadata.select(*meta_expressions)

        agg_columns = ["_metadata_key", "COUNT(*) AS _meta_count"]
        agg_columns.extend(f"ANY_VALUE(_meta_{field}) AS _meta_{field}" for field in meta_fields)
        meta_aggregated = meta_projected.query(
            "meta_projected",
            f"SELECT {', '.join(agg_columns)} FROM meta_projected "
            "WHERE _metadata_key IS NOT NULL GROUP BY _metadata_key",
        )
        return qa_normalized.join(meta_aggregated, "_qa_key = _metadata_key", how="left")

    @staticmethod
    def _classify(
        joined: DuckDBPyRelation,
        columns: dict[str, str],
        metadata_columns: dict[str, str],
    ) -> DuckDBPyRelation:
        select_fields = [
            f"CASE WHEN _meta_count = 1 THEN COALESCE({field}, _meta_{field}) ELSE {field} END AS {field}"
            if field in metadata_columns
            else field
            for field in SILVER_FIELDS
        ]
        reason_parts = [
            "CASE WHEN question_text IS NULL THEN 'missing question_text' END",
            "CASE WHEN answer IS NULL THEN 'missing answer' END",
        ]
        if "_meta_count" in joined.columns:
            reason_parts.extend(
                [
                    "CASE WHEN _meta_count IS NULL THEN 'missing metadata match' END",
                    "CASE WHEN _meta_count > 1 THEN 'ambiguous metadata match' END",
                ]
            )
        for field in SILVER_FIELDS:
            if field in metadata_columns and field in columns:
                reason_parts.append(
                    f"CASE WHEN _meta_count = 1 AND {field} IS NOT NULL AND _meta_{field} IS NOT NULL "
                    f"AND {field} <> _meta_{field} THEN 'conflicting {field}' END"
                )
        reason_sql = f"concat_ws('; ', {', '.join(reason_parts)}) AS row_issue"
        select_sql = ", ".join((*select_fields, "source_row", reason_sql))
        merged = joined.query("joined", f"SELECT {select_sql} FROM joined")
        # Check the final values because metadata can fill a missing QA identifier or answer_type.
        # The importer reads a whitespace-only answer_type as blank, so it stays usable here.
        allowed_answer_types = ", ".join(f"'{value}'" for value in ("", *ANSWER_TYPES))
        return merged.query(
            "merged",
            f"""SELECT *, concat_ws('; ', NULLIF(row_issue, ''),
                CASE WHEN lower(trim(answer_type, E' \\t\\r\\n')) NOT IN ({allowed_answer_types})
                    THEN 'unsupported answer_type' END,
                CASE WHEN qa_id IS NOT NULL AND count(*) OVER (PARTITION BY qa_id) > 1
                    THEN 'duplicate qa_id' END) AS reason FROM merged""",
        )

    @staticmethod
    def _trimmed_text(source_column: str) -> duckdb.Expression:
        return FunctionExpression(
            "nullif",
            FunctionExpression("trim", ColumnExpression(source_column).cast("VARCHAR")),
            ConstantExpression(""),
        )
