"""Text-based glossary checks for translation."""

import pytest

from src.app_config import load_pipeline_config
from src.translation.glossary import GlossarySettings, mentions_term
from src.translation.service import translation_payload


def test_glossary_is_relative_to_config_and_matches_both_sides_of_a_comparison(tmp_path):
    config = tmp_path / "pipeline.yaml"
    config.write_text("glossary: {path: terms.csv, version: v1}")
    (tmp_path / "terms.csv").write_text(
        "source,target\nDowny mildew,sương mai\nPowdery mildew,phấn trắng\ntea,chè\n", encoding="utf-8"
    )
    terms = load_pipeline_config(config).glossary.load()
    payload = translation_payload("Downy mildew?", "Powdery mildew, not downy mildew.", terms)
    assert payload["question_glossary"] == {"downy mildew": "sương mai"}
    assert payload["answer_glossary"] == {"powdery mildew": "phấn trắng", "downy mildew": "sương mai"}


def test_unmatched_text_has_no_glossary_fields():
    assert translation_payload("What?", "Unknown", {"tea": "chè"}) == {
        "question_english": "What?",
        "answer_english": "Unknown",
    }


@pytest.mark.parametrize(
    "csv_text",
    [
        "source,target\n",
        "source,target\n,chè",
        "source,target\ntea,  ",
        "source,target\ntea,chè\n TEA ,trà",
        "crop,disease,crop_vi,disease_vi\n",
    ],
)
def test_invalid_or_ambiguous_terms_fail_before_translation(tmp_path, csv_text):
    path = tmp_path / "terms.csv"
    path.write_text(csv_text, encoding="utf-8")
    with pytest.raises(ValueError):
        GlossarySettings(path=path, version="v1").load()


@pytest.mark.parametrize(
    ("text", "term", "expected"),
    [
        ("Steady growth", "tea", False),
        ("Tea, healthy", "tea", True),
        ("Esca (Black Measles)?", "esca (black measles)", True),
        ("ĐỐM  LA\u0301 đỏ", "đốm lá đỏ", True),
    ],
)
def test_mentions_term(text, term, expected):
    assert mentions_term(text, term) is expected
