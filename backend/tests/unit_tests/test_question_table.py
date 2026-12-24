import csv
import hashlib
import json
from pathlib import Path

import pytest

from src.app_config import QuestionTableSettings, load_pipeline_config
from src.translation.question_table import export_question_table

COLUMNS = ["split", "question", "question_category", "answer"]
HEADER = ["question_en", "question_category", "train_pair_count", "unique_train_answer_count", "question_vi"]
SETTINGS = QuestionTableSettings.model_validate(
    {
        "source_columns": {
            "split": "split",
            "question": "question",
            "question_category": "question_category",
            "answer": "answer",
        },
        "table_columns": {
            "question": "question_en",
            "question_category": "question_category",
            "train_pair_count": "train_pair_count",
            "unique_answer_count": "unique_train_answer_count",
            "translation": "question_vi",
        },
    }
)


def write_source(path, rows, columns=COLUMNS, encoding="utf-8"):
    with path.open("w", encoding=encoding, newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        writer.writerows(rows)
    return path


def export(tmp_path, rows, **csv_options):
    output_directory = tmp_path / "out"
    output_directory.mkdir()
    export_question_table(
        write_source(tmp_path / "source.csv", rows, **csv_options), "release-1", output_directory, SETTINGS
    )
    return output_directory


def read_table(output_directory):
    with (output_directory / "questions.csv").open(encoding="utf-8-sig", newline="") as file:
        return list(csv.reader(file))


def test_train_questions_are_counted_with_their_unique_answers(tmp_path):
    output_directory = export(
        tmp_path,
        [
            ["img-1", "train", "What is shown?", "identification", "a leaf"],
            ["img-2", "train", "What is shown?", "identification", "a leaf"],
            ["img-3", "train", "What is shown?", "identification", "a stem"],
            ["img-4", "train", "What is shown?", "diagnosis", "rot"],
            ["img-5", "val", "What is shown?", "identification", "a root"],
            ["img-6", "test", "Only in test?", "identification", "no"],
            ["img-7", "Train", "Capitalised split?", "identification", "no"],
            ["img-8", "train ", "Padded split?", "identification", "no"],
        ],
        columns=["image_id", *COLUMNS],
    )

    assert read_table(output_directory) == [
        HEADER,
        ["What is shown?", "identification", "3", "2", ""],
        ["What is shown?", "diagnosis", "1", "1", ""],
    ]


def test_rows_are_sorted_by_count_then_question_then_category(tmp_path):
    frequent = ["train", "zeta?", "b", "x"]
    output_directory = export(
        tmp_path,
        [
            ["train", "beta?", "a", "x"],
            ["train", "alpha?", "b", "x"],
            *[frequent] * 10,
            ["train", "alpha?", "a", "x"],
            ["train", "gamma?", "a", "x"],
            ["train", "gamma?", "a", "x"],
        ],
    )

    assert [row[:3] for row in read_table(output_directory)[1:]] == [
        ["zeta?", "b", "10"],
        ["gamma?", "a", "2"],
        ["alpha?", "a", "1"],
        ["alpha?", "b", "1"],
        ["beta?", "a", "1"],
    ]


def test_row_order_of_the_input_does_not_change_the_table(tmp_path):
    rows = [
        ["train", "beta?", "a", "x"],
        ["train", "Beta?", "a", "y"],
        ["train", "beta?", "", "x"],
        ["train", "beta? ", "a", "x"],
        ["train", "alpha?", "b", "x"],
        ["train", "alpha?", "a", "x"],
        ["train", "alpha?", "a", "y"],
    ]
    for name in ("forward", "backward"):
        (tmp_path / name).mkdir()

    forward = export(tmp_path / "forward", rows)
    backward = export(tmp_path / "backward", rows[::-1])

    assert (forward / "questions.csv").read_bytes() == (backward / "questions.csv").read_bytes()


@pytest.mark.parametrize("missing", COLUMNS)
def test_missing_column_is_named_and_nothing_is_written(tmp_path, missing):
    columns = [column for column in COLUMNS if column != missing]
    source_path = write_source(tmp_path / "source.csv", [["train"] * len(columns)], columns=columns)
    output_directory = tmp_path / "out"
    output_directory.mkdir()

    # Quoted or bare, but not as part of another name: "question" is a prefix of "question_category".
    with pytest.raises(ValueError, match=rf"\b{missing}\b"):
        export_question_table(source_path, "release-1", output_directory, SETTINGS)

    assert list(output_directory.iterdir()) == []


@pytest.mark.parametrize(
    ("name", "content"),
    [
        pytest.param(
            "questions.csv",
            ",".join(HEADER) + "\r\nWhat?,a,1,1,Cái gì?\r\n",
            id="translated_table",
        ),
        pytest.param("manifest.json", '{"release_id": "earlier"}', id="manifest_only"),
    ],
)
def test_existing_output_blocks_the_export_and_is_left_intact(tmp_path, name, content):
    source_path = write_source(tmp_path / "source.csv", [["train", "What?", "a", "x"]])
    output_directory = tmp_path / "out"
    output_directory.mkdir()
    existing = output_directory / name
    existing.write_bytes(content.encode("utf-8-sig"))

    with pytest.raises(FileExistsError):
        export_question_table(source_path, "release-1", output_directory, SETTINGS)

    assert existing.read_bytes() == content.encode("utf-8-sig")
    assert list(output_directory.iterdir()) == [existing]


def test_blank_category_is_kept_as_its_own_group(tmp_path):
    output_directory = export(
        tmp_path,
        [
            ["train", "What?", "", "x"],
            ["train", "What?", "", "y"],
            ["train", "What?", "a", "x"],
        ],
    )

    assert read_table(output_directory)[1:] == [
        ["What?", "", "2", "2", ""],
        ["What?", "a", "1", "1", ""],
    ]


def test_whitespace_and_case_variants_stay_separate(tmp_path):
    output_directory = export(
        tmp_path,
        [
            ["train", "what?", "a", "x"],
            ["train", "What?", "a", "x"],
            ["train", " what?", "a", "x"],
            ["train", "what? ", "a", "x"],
            ["train", "what?", "A", "x"],
            ["train", "what?", "a ", "x"],
        ],
    )

    assert sorted(row[:3] for row in read_table(output_directory)[1:]) == [
        [" what?", "a", "1"],
        ["What?", "a", "1"],
        ["what?", "A", "1"],
        ["what?", "a", "1"],
        ["what?", "a ", "1"],
        ["what? ", "a", "1"],
    ]


@pytest.mark.parametrize(
    "question",
    [
        pytest.param("Leaf, stem, or root?", id="commas"),
        pytest.param('Is this "healthy"?', id="quotes"),
        pytest.param("Look closely.\nWhat is shown?", id="newline"),
        pytest.param("Lá này bị bệnh gì?", id="vietnamese"),
        pytest.param("Is it 25 °C — or µ-scale 葉?", id="other_non_ascii"),
    ],
)
def test_question_and_category_text_round_trips(tmp_path, question):
    category = f"about: {question}"

    output_directory = export(tmp_path, [["train", question, category, "x"]])

    assert read_table(output_directory)[1:] == [[question, category, "1", "1", ""]]


def test_table_starts_with_the_utf8_bom(tmp_path):
    output_directory = export(tmp_path, [["train", "What?", "a", "x"]])

    assert (output_directory / "questions.csv").read_bytes().startswith(b"\xef\xbb\xbfquestion_en,")


def test_input_with_a_bom_is_read(tmp_path):
    # The BOM sticks to the first header name, so that name has to be a required column.
    output_directory = export(tmp_path, [["train", "What?", "a", "x"]], encoding="utf-8-sig")

    assert read_table(output_directory)[1:] == [["What?", "a", "1", "1", ""]]


def test_manifest_records_the_release_source_hash_and_counts(tmp_path):
    output_directory = export(
        tmp_path,
        [
            ["train", "What?", "a", "x"],
            ["train", "What?", "a", "y"],
            ["train", "What?", "b", "x"],
            ["val", "Where?", "a", "x"],
        ],
        encoding="utf-8-sig",
    )

    assert json.loads((output_directory / "manifest.json").read_text(encoding="utf-8")) == {
        "release_id": "release-1",
        "source_sha256": hashlib.sha256((tmp_path / "source.csv").read_bytes()).hexdigest(),
        "train_pairs": 3,
        "question_groups": 2,
    }


def test_column_names_come_from_the_settings(tmp_path):
    settings = QuestionTableSettings.model_validate(
        {
            "source_columns": {"split": "part", "question": "text", "question_category": "kind", "answer": "reply"},
            "table_columns": {
                "question": "English",
                "question_category": "Kind",
                "train_pair_count": "Pairs",
                "unique_answer_count": "Answers",
                "translation": "Vietnamese",
            },
        }
    )
    source_path = write_source(
        tmp_path / "source.csv", [["train", "What?", "a", "x"]], columns=["part", "text", "kind", "reply"]
    )

    export_question_table(source_path, "release-1", tmp_path, settings)

    assert read_table(tmp_path) == [
        ["English", "Kind", "Pairs", "Answers", "Vietnamese"],
        ["What?", "a", "1", "1", ""],
    ]


def test_default_config_defines_the_question_table_columns():
    assert load_pipeline_config(Path("configs/default.yaml")).question_table == SETTINGS
