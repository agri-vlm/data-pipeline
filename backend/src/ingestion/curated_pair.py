"""Reads selected QA pairs from the joined Gold EN table."""

from pathlib import Path
from typing import Annotated, Literal

import duckdb
from pydantic import BaseModel, ConfigDict, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class CuratedColumns(BaseModel):
    """Source names for joined English records. Override only the columns that differ."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    pair_id: Text = "qa_id"
    image_id: Text = "image_id"
    image_reference: Text | None = None
    group_id: Text = "split_group_id"
    split: Text = "split"
    question_type: Text = "question_category"
    question_english: Text = "question"
    answer_english: Text = "answer"
    answer_type: Text | None = None
    crop: Text = "crop"
    disease: Text = "disease"
    category: Text = "category"
    severity: Text = "severity"


class ImageLabels(BaseModel):
    crop: Text
    disease: Text
    category: Text
    severity: Text


class CuratedPair(BaseModel):
    pair_id: Text
    image_id: Text
    image_reference: Text
    group_id: Text
    split: Literal["train", "validation", "test", "held"]
    question_type: Text
    question_english: Text
    answer_english: Text
    answer_type: Literal["open", "closed"] | None = None
    labels: ImageLabels


def load_pairs(source: Path, pair_ids: list[str], columns: CuratedColumns) -> list[CuratedPair]:
    """Return selected pairs in request order, rejecting missing or ambiguous rows."""
    with duckdb.connect() as connection:
        table = connection.read_parquet(str(source))
        mapping = columns.model_dump()
        mapping["image_reference"] = columns.image_reference or columns.image_id
        if columns.answer_type is None:
            if "answer_type" in table.columns:
                mapping["answer_type"] = "answer_type"
            else:
                mapping.pop("answer_type")
        if missing := set(mapping.values()) - set(table.columns):
            raise ValueError(f"Missing source columns: {sorted(missing)}")
        projection = [duckdb.ColumnExpression(name).alias(field) for field, name in mapping.items()]
        table.select(*projection).create_view("curated")
        rows = connection.execute("SELECT * FROM curated WHERE pair_id IN (SELECT unnest(?))", [pair_ids])
        pairs = {}
        for row in rows.fetchall():
            record = dict(zip(mapping, row, strict=True))
            record["labels"] = {name: record.pop(name) for name in ImageLabels.model_fields}
            if record["split"] == "val":
                record["split"] = "validation"
            if "answer_type" in record:
                raw_type = record["answer_type"]
                record["answer_type"] = (
                    raw_type.strip().casefold() if isinstance(raw_type, str) and raw_type.strip() else None
                )
            pair = CuratedPair.model_validate(record)
            if pair.pair_id in pairs:
                raise ValueError(f"Duplicate English pair: {pair.pair_id}")
            pairs[pair.pair_id] = pair
    if missing := set(pair_ids) - pairs.keys():
        raise ValueError(f"Unknown English pair: {min(missing)}")
    return [pairs[key] for key in pair_ids]


def list_pair_ids(source: Path, columns: CuratedColumns) -> list[str]:
    """Return the pair ID of every row, in a stable order."""
    with duckdb.connect() as connection:
        table = connection.read_parquet(str(source))
        if columns.pair_id not in table.columns:
            raise ValueError(f"Missing source columns: {[columns.pair_id]}")
        rows = table.select(duckdb.ColumnExpression(columns.pair_id)).fetchall()
    return sorted(str(row[0]) for row in rows)
