"""Checks glossary coverage before translation."""

import pytest

from src.app_config import load_pipeline_config
from src.translation.glossary import mentions_term, require_glossary_coverage


def test_accepts_repeated_pairs_with_both_vietnamese_names():
    labels = [("tea", "red leaf spot")] * 2
    require_glossary_coverage(labels, {("tea", "red leaf spot"): ("chè", "đốm lá đỏ")})


def test_reports_all_missing_and_blank_entries_once_per_crop_and_disease():
    labels = [("tea", "leaf spot"), ("guava", "leaf spot"), ("rice", "blast"), ("tea", "leaf spot")]
    glossary = {
        ("guava", "leaf spot"): ("ổi", "đốm lá"),
        ("rice", "blast"): ("lúa", "  "),
    }

    with pytest.raises(ValueError) as error:
        require_glossary_coverage(labels, glossary)

    assert str(error.value) == "Missing Vietnamese names for: rice / blast, tea / leaf spot"


def test_loads_configured_glossary_relative_to_yaml(tmp_path):
    config = tmp_path / "pipeline.yaml"
    config.write_text("glossary:\n  path: custom.csv\n  version: draft-1\n", encoding="utf-8")
    path = tmp_path / "custom.csv"
    header = "crop,disease,crop_vi,disease_vi\n"
    row = "tea,red leaf spot,chè,đốm lá đỏ\n"
    path.write_text(header + row, encoding="utf-8")
    glossary = load_pipeline_config(config).glossary

    assert glossary.version == "draft-1"
    labels = [("tea", "red leaf spot")]
    assert glossary.load(labels) == {labels[0]: ("chè", "đốm lá đỏ")}
    with pytest.raises(ValueError, match="rice / blast"):
        glossary.load([("rice", "blast")])

    path.write_text(header + row + row, encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate"):
        glossary.load(labels)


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
