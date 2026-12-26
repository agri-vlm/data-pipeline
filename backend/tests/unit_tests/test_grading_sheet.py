import csv

import pytest

from src.calibration.grading_sheet import Grade, GradingItem, build_item_id, export_grading_sheet, load_grades


def item(pair_id: str, **texts) -> GradingItem:
    fields = {
        "question_english": "What is wrong with this leaf?",
        "answer_english": "Rice blast.",
        "question_vietnamese": "Lá này bị gì?",
        "answer_vietnamese": "Bệnh đạo ôn.",
    }
    return GradingItem(pair_id=pair_id, **(fields | texts))


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def write_rows(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


@pytest.fixture
def items():
    return [item(f"pair-{number}") for number in range(8)]


@pytest.fixture
def graded_sheet(tmp_path, items):
    """Exports `items`, lets the test edit the graded rows, and returns the sheet path."""

    def grade(edit=lambda rows: rows):
        path = tmp_path / "graded.csv"
        export_grading_sheet(items, path, seed=1)
        rows = [row | {"has_error": "no"} for row in read_rows(path)]
        write_rows(path, edit(rows))
        return path

    return grade


def test_item_id_depends_on_the_pair_and_the_vietnamese_texts_only():
    base = build_item_id(item("pair-1"))

    assert build_item_id(item("pair-1", question_english="Other?")) == base
    assert build_item_id(item("pair-2")) != base
    assert build_item_id(item("pair-1", question_vietnamese="Lá bị sao?")) != base
    assert build_item_id(item("pair-1", answer_vietnamese="Đạo ôn.")) != base


def test_sheet_holds_each_translation_once_with_empty_grades(tmp_path):
    path = tmp_path / "sheet.csv"

    count = export_grading_sheet([item("pair-1"), item("pair-1"), item("pair-2")], path, seed=1)

    rows = read_rows(path)
    assert count == len(rows) == 2
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert list(rows[0]) == [
        "item_id",
        "pair_id",
        "question_english",
        "answer_english",
        "question_vietnamese",
        "answer_vietnamese",
        "has_error",
        "note",
    ]
    assert {(row["has_error"], row["note"]) for row in rows} == {("", "")}


def test_row_order_depends_on_the_seed_and_not_on_the_input_order(tmp_path, items):
    def order(name, selection, seed):
        export_grading_sheet(selection, tmp_path / name, seed=seed)
        return [row["pair_id"] for row in read_rows(tmp_path / name)]

    first = order("first.csv", items, 1)

    assert order("reversed.csv", items[::-1], 1) == first
    assert order("other.csv", items, 2) != first


def test_export_never_overwrites_a_sheet(tmp_path):
    path = tmp_path / "sheet.csv"
    path.write_text("grades", encoding="utf-8")

    with pytest.raises(FileExistsError):
        export_grading_sheet([item("pair-1")], path, seed=1)

    assert path.read_text(encoding="utf-8") == "grades"


def test_formula_cells_are_neutralized_and_still_match_on_load(tmp_path):
    formulas = item(
        "=pair",
        question_english="+1 leaf?",
        answer_english="-2 spots",
        question_vietnamese="@lá này?",
        answer_vietnamese="'=2 vết",
    )
    path = tmp_path / "sheet.csv"
    export_grading_sheet([formulas], path, seed=1)
    rows = read_rows(path)

    assert not [value for value in rows[0].values() if value.startswith(("=", "+", "-", "@"))]

    write_rows(path, [rows[0] | {"has_error": "yes", "note": "'-thiếu chữ"}])
    grade = load_grades(path, [formulas])[build_item_id(formulas)]

    assert grade.note == "-thiếu chữ"


def test_grades_are_keyed_by_item_id(graded_sheet, items):
    def grade_two(rows):
        rows[0] |= {"has_error": " YES ", "note": " sai tên bệnh "}
        rows[1] |= {"has_error": "No"}
        return rows

    path = graded_sheet(grade_two)
    first, second = read_rows(path)[:2]

    grades = load_grades(path, [*items, items[0]])

    assert len(grades) == len(items)
    assert grades[first["item_id"]] == Grade(item_id=first["item_id"], has_error=True, note="sai tên bệnh")
    assert grades[second["item_id"]] == Grade(item_id=second["item_id"], has_error=False, note=None)


def test_blank_spreadsheet_rows_and_changed_line_endings_are_accepted(tmp_path):
    multiline = item("pair-1", question_vietnamese="Dòng một\nDòng hai")
    path = tmp_path / "sheet.csv"
    export_grading_sheet([multiline], path, seed=1)
    row = read_rows(path)[0] | {"has_error": "no", "question_vietnamese": "Dòng một\r\nDòng hai"}
    write_rows(path, [row, dict.fromkeys(row, "")])

    assert list(load_grades(path, [multiline])) == [build_item_id(multiline)]


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        pytest.param(lambda rows: rows[:1] + rows[2:], "Missing grade for pair pair-", id="missing"),
        pytest.param(lambda rows: [*rows, rows[0] | {"item_id": "other"}], "Row 10: unknown item", id="extra"),
        pytest.param(lambda rows: [*rows, rows[0]], "Row 10: duplicate item", id="duplicate"),
        pytest.param(lambda rows: [rows[0] | {"has_error": " "}, *rows[1:]], "Row 2: blank has_error", id="blank"),
        pytest.param(lambda rows: [rows[0] | {"has_error": "maybe"}, *rows[1:]], "Row 2: .*maybe", id="unknown"),
        pytest.param(
            lambda rows: [rows[0], rows[1] | {"answer_vietnamese": "Sửa."}, *rows[2:]],
            "Row 3: changed answer_vietnamese",
            id="changed_text",
        ),
        pytest.param(
            lambda rows: [{key: value for key, value in row.items() if key != "has_error"} for row in rows],
            "Missing columns has_error",
            id="missing_column",
        ),
    ],
)
def test_incomplete_or_edited_sheets_are_rejected(graded_sheet, items, edit, message):
    path = graded_sheet(edit)

    with pytest.raises(ValueError, match=message):
        load_grades(path, items)
