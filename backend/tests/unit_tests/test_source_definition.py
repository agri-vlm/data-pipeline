import pytest
import yaml

from src.ingestion.source_definition import dump_source_definition, load_source_definition


@pytest.fixture
def load(tmp_path):
    def load_with(**changes):
        settings = {
            "name": "field_photos",
            "revision": "2026-01-01",
            "license": "CC-BY-4.0",
            "root": "data/field",
            "tables": [{"path": "records.csv"}],
            "images": ["photos/*"],
            "columns": {"image_id": "file"},
        }
        path = tmp_path / "source.yaml"
        path.write_text(yaml.safe_dump(settings | changes), encoding="utf-8")
        return load_source_definition(path)

    return load_with


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        pytest.param({"unknown": 1}, "unknown", id="unknown_field"),
        pytest.param({"tables": [{"path": "a.csv", "split": "train"}]}, "split", id="unknown_table_field"),
        pytest.param({"revision": 1}, "revision", id="revision_that_is_not_text"),
        pytest.param({"name": "../outside"}, "not a valid <name>/<revision>", id="name_with_separator"),
        pytest.param({"name": ""}, "not a valid <name>/<revision>", id="empty_name"),
        pytest.param({"revision": ".."}, "not a valid <name>/<revision>", id="parent_revision"),
        pytest.param({"images": [], "image_source": "published_qa"}, "not a valid", id="image_source_without_revision"),
        pytest.param({"images": [], "image_source": "published_qa/.."}, "not a valid", id="parent_image_source"),
        pytest.param({"images": [], "image_source": "published_qa/1/2"}, "not a valid", id="deep_image_source"),
        pytest.param({"tables": []}, "tables must not be empty", id="empty_tables"),
        pytest.param({"image_source": "published_qa/1"}, "exactly one", id="both_image_settings"),
        pytest.param({"images": []}, "exactly one", id="no_image_setting"),
        pytest.param({"columns": {"colour": "crop"}}, "unknown record fields", id="unknown_column_field"),
        pytest.param({"required_values": ["colour"]}, "unknown record fields", id="unknown_required_field"),
        pytest.param(
            {"qa_only": True, "columns": {"question_text": "q", "answer": "a"}},
            "qa_only source must not set images or image_source",
            id="qa_only_with_images",
        ),
        pytest.param(
            {
                "qa_only": True,
                "images": [],
                "image_source": "published_qa/1",
                "columns": {"question_text": "q", "answer": "a"},
            },
            "qa_only source must not set images or image_source",
            id="qa_only_with_image_source",
        ),
        pytest.param(
            {"qa_only": True, "images": [], "columns": {"answer": "a"}},
            "qa_only source must map question_text and answer",
            id="qa_only_missing_question_text",
        ),
        pytest.param(
            {"qa_only": True, "images": [], "columns": {"question_text": "q"}},
            "qa_only source must map question_text and answer",
            id="qa_only_missing_answer",
        ),
    ],
)
def test_invalid_definition_is_rejected(load, changes, message):
    with pytest.raises(ValueError, match=message):
        load(**changes)


def test_definition_is_dumped_without_its_root(load):
    dumped = dump_source_definition(load())

    assert dumped == dump_source_definition(load(root="moved"))
    assert (dumped["tables"], dumped["images"]) == ([{"path": "records.csv", "source_split": None}], ["photos/*"])
    assert "qa_only" not in dumped


def test_qa_only_definition_is_accepted_and_dumped_with_flag(load):
    definition = load(qa_only=True, images=[], columns={"question_text": "q", "answer": "a"})

    assert definition.qa_only is True
    assert dump_source_definition(definition)["qa_only"] is True
