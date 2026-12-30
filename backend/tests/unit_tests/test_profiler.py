import csv
from pathlib import Path

import duckdb

from src.ingestion.profiler import ColumnProfile, SourceProfile, SourceProfiler


def write_csv(path: Path, rows: list[list[str]], encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=encoding, newline="") as file:
        csv.writer(file).writerows(rows)


def test_profile_csv_computes_counts_sample_and_suggestions(tmp_path: Path) -> None:
    csv_path = tmp_path / "records.csv"
    write_csv(
        csv_path,
        [
            ["qa_id", "file", "question", "answer", "split", "leaf_id", "crop", "disease", "category", "severity"],
            ["q1", "a.jpg", "What disease?", "Blight", "train", "leaf-1", "rice", "blight", "fungal", "mild"],
            ["q2", "b.jpg", "What crop?", "Rice", "train", "leaf-2", "rice", "blight", "fungal", "severe"],
            ["q3", "c.jpg", "Any spots?", "Yes", "val", "leaf-3", "corn", "rust", "fungal", "mild"],
            ["q4", "d.jpg", "Healthy?", "No", "val", "leaf-4", "corn", "rust", "fungal", "mild"],
            ["q5", "e.jpg", "Color?", "Brown", "test", "leaf-5", "rice", "blight", "fungal", "severe"],
            ["q6", "f.jpg", "Stage?", "Early", "test", "leaf-6", "rice", "blight", "fungal", "mild"],
        ],
    )

    profile = SourceProfiler().profile(csv_path)

    assert isinstance(profile, SourceProfile)
    assert profile.row_count == 6
    assert len(profile.sample) == 5
    assert profile.sample[0]["file"] == "a.jpg"
    assert profile.suggestions["qa_id"] == "qa_id"
    assert profile.suggestions["image_id"] == "file"
    assert profile.suggestions["question_text"] == "question"
    assert profile.suggestions["answer"] == "answer"
    assert profile.suggestions["source_split"] == "split"
    assert profile.suggestions["group_key"] == "leaf_id"
    assert profile.warnings == []

    crop_profile = next(column for column in profile.columns if column.name == "crop")
    assert crop_profile == ColumnProfile(name="crop", type="VARCHAR", null_count=0, distinct_count=2)


def test_profile_parquet_reads_types_nulls_and_casts_sample_to_text(tmp_path: Path) -> None:
    parquet_path = tmp_path / "records.PARQUET"
    with duckdb.connect() as connection:
        connection.sql(
            """
            SELECT * FROM (VALUES
                ('q1', 'a.jpg', 1, DATE '2026-01-02', 'rice', 'blight', 'fungal', 'mild'),
                ('q2', 'b.jpg', NULL, DATE '2026-01-03', 'rice', NULL, 'fungal', 'severe')
            ) AS t(qa_id, file, score, taken, crop, disease, category, severity)
            """
        ).write_parquet(str(parquet_path))

    profile = SourceProfiler().profile(parquet_path)

    assert profile.row_count == 2
    assert profile.sample[0]["score"] == "1"
    assert profile.sample[0]["taken"] == "2026-01-02"
    assert profile.sample[1]["score"] is None

    score_profile = next(column for column in profile.columns if column.name == "score")
    assert score_profile.type == "INTEGER"
    assert score_profile.null_count == 1
    assert score_profile.distinct_count == 1
    assert any("Optional field 'disease' (column 'disease') has 1 blank or null values" in w for w in profile.warnings)


def test_profile_warns_on_duplicate_nonblank_qa_id_but_ignores_blank_qa_id(tmp_path: Path) -> None:
    csv_path = tmp_path / "records.csv"
    write_csv(
        csv_path,
        [
            ["qa_id", "file", "crop", "disease", "category", "severity"],
            ["q1", "a.jpg", "rice", "blight", "fungal", "mild"],
            ["q1", "b.jpg", "rice", "blight", "fungal", "mild"],
            ["", "c.jpg", "rice", "blight", "fungal", "mild"],
            ["   ", "d.jpg", "rice", "blight", "fungal", "mild"],
        ],
    )

    profile = SourceProfiler().profile(csv_path)

    assert any("Duplicate nonblank qa_id" in warning and "1 duplicate rows" in warning for warning in profile.warnings)


def test_profile_distinguishes_nonexistent_and_blank_optional_fields(tmp_path: Path) -> None:
    csv_path = tmp_path / "records.csv"
    write_csv(
        csv_path,
        [
            ["file", "crop", "disease"],
            ["a.jpg", "rice", ""],
            ["b.jpg", " ", "blight"],
        ],
    )

    profile = SourceProfiler().profile(csv_path)

    assert "Optional field 'crop' (column 'crop') has 1 blank or null values" in profile.warnings
    assert "Optional field 'disease' (column 'disease') has 1 blank or null values" in profile.warnings
    assert "Optional field 'category' has no matching column" in profile.warnings
    assert "Optional field 'severity' has no matching column" in profile.warnings


def test_profile_json_lines_preserves_identifiers(tmp_path: Path) -> None:
    path = tmp_path / "metadata.jsonl"
    path.write_text('{"image_id":"001","split_group_id":"02"}\n{"image_id":"002","split_group_id":"03"}')
    profile = SourceProfiler().profile(path)
    assert profile.row_count == 2
    assert profile.sample[0]["image_id"] == "001"
    assert profile.suggestions["split_group_id"] == "split_group_id"


def test_profile_handles_untrusted_column_names_safely(tmp_path: Path) -> None:
    csv_path = tmp_path / "weird.csv"
    weird_column = 'crop"; DROP TABLE x; --'
    write_csv(csv_path, [["file", weird_column], ["a.jpg", "rice"]])

    profile = SourceProfiler().profile(csv_path)

    assert profile.row_count == 1
    assert [column.name for column in profile.columns] == ["file", weird_column]
    assert profile.sample == [{"file": "a.jpg", weird_column: "rice"}]
