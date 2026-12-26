"""Text-based glossary checks for translation."""

import pytest

from src.translation.glossary import GlossarySettings, mentions_term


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
