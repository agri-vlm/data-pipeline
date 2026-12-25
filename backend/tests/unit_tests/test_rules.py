import unicodedata
from pathlib import Path

import pytest

from src.app_config import load_pipeline_config
from src.validation.rules import RuleFlag, TranslationRule, TranslationRuleSettings, check_translation

DEFAULT_SETTINGS = load_pipeline_config(Path("configs/default.yaml")).translation_rules


def number_mismatch(*details):
    return [RuleFlag(TranslationRule.NUMBER_MISMATCH, details)]


def leftover_english(*details):
    return [RuleFlag(TranslationRule.LEFTOVER_ENGLISH, details)]


@pytest.mark.parametrize(
    ("english_text", "vietnamese_text", "details"),
    [
        pytest.param("Wait 3 days.", "Chờ vài ngày.", ["missing 3"], id="missing"),
        pytest.param("Wait a few days.", "Chờ 3 ngày.", ["extra 3"], id="extra"),
        pytest.param("Wait 3 days.", "Chờ 5 ngày.", ["missing 3", "extra 5"], id="changed"),
        pytest.param("2 leaves on 2 plants", "2 lá trên cây", ["missing 2"], id="repeated_number_dropped"),
        pytest.param("within 1-2 weeks", "trong 1-3 tuần", ["missing 2", "extra 3"], id="range_end"),
        pytest.param("30% of the leaf", "40% diện tích lá", ["missing 30", "extra 40"], id="percentage"),
        pytest.param("2.5 ml", "25 ml", ["missing 2.5", "extra 25"], id="decimal_mark_lost"),
        pytest.param("1,500 plants", "1.600 cây", ["missing 1500", "extra 1600"], id="thousands"),
        pytest.param("two weeks", "2 tuần", ["extra 2"], id="known_false_alarm_for_spelled_out_number"),
    ],
)
def test_number_mismatch_names_the_numbers(english_text, vietnamese_text, details):
    assert check_translation(english_text, vietnamese_text, DEFAULT_SETTINGS) == number_mismatch(*details)


@pytest.mark.parametrize(
    ("english_text", "vietnamese_text"),
    [
        pytest.param("3 leaves on 5 plants", "5 cây có 3 lá", id="other_order"),
        pytest.param("within 1-2 weeks", "trong 1–2 tuần", id="range_with_en_dash"),
        pytest.param("within 1-2 weeks", "trong 1 đến 2 tuần", id="range_in_words"),
        pytest.param("30% of the leaf", "30 phần trăm diện tích lá", id="percentage_in_words"),
        pytest.param("2.5 ml", "2,5 ml", id="decimal_comma"),
        pytest.param("2.5 ml", "2.5 ml", id="decimal_point_kept"),
        pytest.param("0.125 ml", "0,125 ml", id="three_decimals"),
        pytest.param("1.125 ml", "1,125 ml", id="three_decimals_above_one"),
        pytest.param("1,500 plants", "1.500 cây", id="thousands_point"),
        pytest.param("1,500 plants", "1,500 cây", id="thousands_comma_kept"),
        pytest.param("1 field, 1,000 plants", "1.000 cây trên 1 ruộng", id="thousands_beside_a_small_number"),
        pytest.param("1,500,000.5 kg", "1.500.000,5 kg", id="thousands_and_decimal"),
        pytest.param("1,500,000 plants", "1.500.000 cây", id="millions"),
        pytest.param("It takes 2.", "Mất 2, có thể hơn.", id="sentence_punctuation"),
    ],
)
def test_same_numbers_are_not_flagged(english_text, vietnamese_text):
    assert check_translation(english_text, vietnamese_text, DEFAULT_SETTINGS) == []


def test_leftover_english_names_each_word_once_in_order():
    flags = check_translation(
        "Powdery mildew. The mildew spreads.", "Bệnh Powdery MILDEW. Loại mildew này lan rộng.", DEFAULT_SETTINGS
    )

    assert flags == leftover_english("powdery", "mildew")


def test_english_words_come_from_the_settings_and_match_whole_words():
    settings = TranslationRuleSettings(english_words=["leaf"])

    assert check_translation("", "leaflet, mildew", settings) == []
    assert check_translation("", "leaf-curl", settings) == leftover_english("leaf")


@pytest.mark.parametrize(
    "vietnamese_text",
    [
        pytest.param("Nấm Phytophthora infestans và Alternaria solani gây bệnh.", id="fungi"),
        pytest.param("Vi khuẩn Pseudomonas syringae pv. tomato gây bệnh.", id="pathovar"),
        pytest.param("Vi khuẩn Candidatus Liberibacter asiaticus trên Citrus sinensis.", id="citrus"),
        pytest.param("Phun mancozeb, chlorothalonil, azoxystrobin hoặc streptomycin.", id="drugs"),
    ],
)
def test_latin_and_drug_names_are_not_flagged(vietnamese_text):
    assert check_translation("", vietnamese_text, DEFAULT_SETTINGS) == []


def test_unaccented_vietnamese_words_are_not_flagged():
    vietnamese_text = "Do virus lan to, than và then cài; can thiệp so với in ấn, may áo, an toàn, tan ra, no đủ."

    assert check_translation("", vietnamese_text, DEFAULT_SETTINGS) == []


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_correct_translation_has_no_flags(form):
    english_text = "Yes, the leaf spot could spread within 1-2 weeks at 20-25°C."
    vietnamese_text = "Có, bệnh đốm lá có thể lan rộng trong 1-2 tuần ở 20-25°C."

    assert check_translation(english_text, unicodedata.normalize(form, vietnamese_text), DEFAULT_SETTINGS) == []


def test_both_rules_can_flag_one_translation():
    assert check_translation("3 leaves", "4 leaves", DEFAULT_SETTINGS) == [
        *number_mismatch("missing 3", "extra 4"),
        *leftover_english("leaves"),
    ]


@pytest.mark.parametrize("word", ["Leaf", "leaf spot", ""])
def test_word_that_could_never_match_is_rejected(word):
    with pytest.raises(ValueError, match="english_words"):
        TranslationRuleSettings(english_words=[word])


def test_added_labels_are_checked_per_field():
    terms = {"tea": "chè", "red leaf spot": "đốm lá đỏ"}
    assert check_translation("What disease?", "Chè bị đốm lá đỏ?", DEFAULT_SETTINGS, glossary=terms) == [
        RuleFlag(TranslationRule.ADDED_LABEL, ("chè", "đốm lá đỏ"))
    ]
    assert not check_translation("Red LEAF spot", "Đốm lá đỏ", DEFAULT_SETTINGS, glossary=terms)


def test_disease_from_answer_is_flagged_when_inserted_into_question():
    glossary = {"powdery mildew": "phấn trắng"}
    flags = check_translation(
        "Could this be downy mildew instead?",
        "Đây có thể là sương mai thay vì phấn trắng không?",
        DEFAULT_SETTINGS,
        glossary=glossary,
    )
    assert flags == [RuleFlag(TranslationRule.ADDED_LABEL, ("phấn trắng",))]
    assert not check_translation("It is powdery mildew.", "Đây là phấn trắng.", DEFAULT_SETTINGS, glossary=glossary)


def test_shared_translations_and_nested_terms_do_not_raise_duplicate_warnings():
    glossary = {"burned leaf": "cháy lá", "leaf blight": "cháy lá", "gray blight": "cháy lá xám"}
    assert not check_translation("Burned leaf", "Cháy lá", DEFAULT_SETTINGS, glossary=glossary)
    assert not check_translation("Gray blight", "Cháy lá xám", DEFAULT_SETTINGS, glossary=glossary)
    assert check_translation("Gray blight", "Cháy lá xám và cháy lá", DEFAULT_SETTINGS, glossary=glossary) == [
        RuleFlag(TranslationRule.ADDED_LABEL, ("cháy lá",))
    ]
