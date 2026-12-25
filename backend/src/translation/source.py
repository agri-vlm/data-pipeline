"""Reads selected QA pairs from the joined Gold EN table."""

from pathlib import Path

import duckdb

from src.translation.schema import CuratedPair


def load_pairs(source: Path, pair_ids: list[str]) -> list[CuratedPair]:
    """Return selected pairs in request order, rejecting missing or ambiguous rows."""
    with duckdb.connect() as connection:
        rows = connection.execute(
            """
            SELECT qa_id AS pair_id, image_id, image_id AS image_reference, split_group_id AS group_id,
                   CASE WHEN split = 'val' THEN 'validation' ELSE split END AS split,
                   question_category AS question_type, question AS question_english, answer AS answer_english,
                   struct_pack(crop := crop, disease := disease, category := category, severity := severity) AS labels
            FROM read_parquet(?)
            WHERE qa_id IN (SELECT unnest(?))
        """,
            [str(source), pair_ids],
        )
        columns = [column[0] for column in rows.description]
        pairs = {}
        for row in rows.fetchall():
            pair = CuratedPair.model_validate(dict(zip(columns, row, strict=True)))
            if pair.pair_id in pairs:
                raise ValueError(f"Duplicate English pair: {pair.pair_id}")
            pairs[pair.pair_id] = pair
    if missing := set(pair_ids) - pairs.keys():
        raise ValueError(f"Unknown English pair: {min(missing)}")
    return [pairs[key] for key in pair_ids]
