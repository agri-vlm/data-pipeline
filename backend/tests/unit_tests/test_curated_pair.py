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
    assert pairs[0].answer_type is None
    with pytest.raises(ValueError, match="Missing source columns"):
        load_pairs(source, ["a"], CuratedColumns())


def test_load_answer_type_from_default_or_override_column(tmp_path):
    default_source = tmp_path / "default.parquet"
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT id AS qa_id, 'img' AS image_id, 'leaf' AS split_group_id, 'train' AS split,
                   'diagnosis' AS question_category, 'Q' AS question, 'A' AS answer,
                   'tea' AS crop, 'blight' AS disease, 'disease' AS category, 'UNKNOWN' AS severity,
                   answer_type
            FROM (VALUES ('a', 'open'), ('b', 'closed'), ('c', ''), ('d', NULL)) pairs(id, answer_type)
        """).write_parquet(str(default_source))

    pairs = load_pairs(default_source, ["a", "b", "c", "d"], CuratedColumns())
    assert [pair.answer_type for pair in pairs] == ["open", "closed", None, None]

    override_source = tmp_path / "override.parquet"
    with duckdb.connect() as connection:
        connection.sql("""
            SELECT 'a' AS qa_id, 'img' AS image_id, 'leaf' AS split_group_id, 'train' AS split,
                   'diagnosis' AS question_category, 'Q' AS question, 'A' AS answer,
                   'tea' AS crop, 'blight' AS disease, 'disease' AS category, 'UNKNOWN' AS severity,
                   'closed' AS kind
        """).write_parquet(str(override_source))

    pairs = load_pairs(override_source, ["a"], CuratedColumns(answer_type="kind"))
    assert pairs[0].answer_type == "closed"
    with pytest.raises(ValueError, match="Missing source columns"):
        load_pairs(default_source, ["a"], CuratedColumns(answer_type="kind"))
