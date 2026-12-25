"""Checks the boundary between joined English tables and translation."""

import duckdb
import pytest

from src.ingestion.curated_pair import CuratedColumns, load_pairs


def test_read_renamed_columns_and_preserve_metadata(tmp_path):
    source = tmp_path / "joined.parquet"
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT id AS item, 'img' AS photo, 'img.jpg' AS location, 'leaf' AS cluster,
                   'val' AS split, 'diagnosis' AS question_category, 'Which disease?' AS "source text",
                   'Unknown' AS response, 'unlisted' AS plant, 'unknown' AS disease,
                   'other' AS category, 'UNKNOWN' AS severity
            FROM (VALUES ('a'), ('b')) pairs(id)
        """).write_parquet(str(source))
    columns = CuratedColumns(
        pair_id="item",
        image_id="photo",
        image_reference="location",
        group_id="cluster",
        question_english="source text",
        answer_english="response",
        crop="plant",
    )
    pairs = load_pairs(source, ["b", "a"], columns)
    assert [pair.pair_id for pair in pairs] == ["b", "a"]
    assert pairs[0].image_reference == "img.jpg"
    assert pairs[0].labels.crop == "unlisted"
    assert pairs[0].question_english == "Which disease?"
    assert pairs[0].split == "validation"
    with pytest.raises(ValueError, match="Missing source columns"):
        load_pairs(source, ["a"], CuratedColumns())
