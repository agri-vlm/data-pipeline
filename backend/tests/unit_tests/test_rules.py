import unicodedata
from pathlib import Path

import pytest

from src.app_config import load_pipeline_config
from src.translation.schema import TranslatedPair
from src.validation.rules import TranslationRule, TranslationRuleSettings, check_pair
from src.validation.schema import PersistedRuleFlag

DEFAULT_SETTINGS = load_pipeline_config(Path("configs/default.yaml")).translation_rules


def number_mismatch(*details):
    return [PersistedRuleFlag(rule=TranslationRule.NUMBER_MISMATCH, details=details, field="question")]


def leftover_english(*details):
    return [PersistedRuleFlag(rule=TranslationRule.LEFTOVER_ENGLISH, details=details, field="question")]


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
    assert check_question(english_text, vietnamese_text) == number_mismatch(*details)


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
    assert check_question(english_text, vietnamese_text) == []


def test_leftover_english_names_each_word_once_in_order():
    flags = check_question("Powdery mildew. The mildew spreads.", "Bệnh Powdery MILDEW. Loại mildew này lan rộng.")

    assert flags == leftover_english("powdery", "mildew")


def test_english_words_come_from_the_settings_and_match_whole_words():
    settings = TranslationRuleSettings(english_words=["leaf"])

    assert check_question("", "leaflet, mildew", settings) == []
    assert check_question("", "leaf-curl", settings) == leftover_english("leaf")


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
    assert check_question("", vietnamese_text) == []


def test_unaccented_vietnamese_words_are_not_flagged():
    vietnamese_text = "Do virus lan to, than và then cài; can thiệp so với in ấn, may áo, an toàn, tan ra, no đủ."

    assert check_question("", vietnamese_text) == []


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_correct_translation_has_no_flags(form):
    english_text = "Yes, the leaf spot could spread within 1-2 weeks at 20-25°C."
    vietnamese_text = "Có, bệnh đốm lá có thể lan rộng trong 1-2 tuần ở 20-25°C."

    assert check_question(english_text, unicodedata.normalize(form, vietnamese_text)) == []


def test_both_rules_can_flag_one_translation():
    assert check_question("3 leaves", "4 leaves") == [
        *number_mismatch("missing 3", "extra 4"),
        *leftover_english("leaves"),
    ]


@pytest.mark.parametrize("word", ["Leaf", "leaf spot", ""])
def test_word_that_could_never_match_is_rejected(word):
    with pytest.raises(ValueError, match="english_words"):
        TranslationRuleSettings(english_words=[word])


def test_added_labels_are_checked_per_field():
    terms = {"tea": "chè", "red leaf spot": "đốm lá đỏ"}
    assert check_question("What disease?", "Chè bị đốm lá đỏ?", glossary=terms) == [
        PersistedRuleFlag(
            rule=TranslationRule.ADDED_LABEL,
            details=("chè", "đốm lá đỏ"),
            severity="warning",
            field="question",
        )
    ]
    assert not check_question("Red LEAF spot", "Đốm lá đỏ", glossary=terms)


def test_disease_from_answer_is_flagged_when_inserted_into_question():
    glossary = {"powdery mildew": "phấn trắng"}
    flags = check_question(
        "Could this be downy mildew instead?",
        "Đây có thể là sương mai thay vì phấn trắng không?",
        glossary=glossary,
    )
    assert flags == [
        PersistedRuleFlag(
            rule=TranslationRule.ADDED_LABEL, details=("phấn trắng",), severity="warning", field="question"
        )
    ]
    assert not check_question("It is powdery mildew.", "Đây là phấn trắng.", glossary=glossary)


def test_shared_translations_and_nested_terms_do_not_raise_duplicate_warnings():
    glossary = {"burned leaf": "cháy lá", "leaf blight": "cháy lá", "gray blight": "cháy lá xám"}
    assert not check_question("Burned leaf", "Cháy lá", glossary=glossary)
    assert not check_question("Gray blight", "Cháy lá xám", glossary=glossary)
    assert check_question("Gray blight", "Cháy lá xám và cháy lá", glossary=glossary) == [
        PersistedRuleFlag(rule=TranslationRule.ADDED_LABEL, details=("cháy lá",), severity="warning", field="question")
    ]


def test_rule_settings_and_flag_defaults():
    settings = TranslationRuleSettings(english_words=["leaf"])
    assert settings.min_english_words == 1
    assert settings.diagnosis_question_types == frozenset({"diagnosis", "specific disease identification"})
    flag = PersistedRuleFlag(rule=TranslationRule.NUMBER_MISMATCH, details=("missing 1",))
    assert flag.severity == "blocking"
    assert flag.field == "pair"
    assert {rule.value for rule in TranslationRule} == {
        "input",
        "missing_label",
        "added_label",
        "number_mismatch",
        "answer_type",
        "leftover_english",
        "answer_leak",
    }
    with pytest.raises(ValueError):
        TranslationRuleSettings(english_words=["leaf"], min_english_words=0)


def make_pair(**overrides) -> TranslatedPair:
    base = {
        "pair_id": "p1",
        "image_id": "img1",
        "image_reference": "img1.jpg",
        "group_id": "g1",
        "split": "train",
        "question_type": "diagnosis",
        "question_english": "What disease is on this leaf?",
        "answer_english": "Powdery mildew.",
        "answer_type": None,
        "labels": {"crop": "tea", "disease": "powdery mildew", "category": "disease", "severity": "UNKNOWN"},
        "question_vietnamese": "Bệnh gì đang xuất hiện trên lá này?",
        "answer_vietnamese": "Bệnh phấn trắng.",
        "run_id": "run1",
        "batch_id": "batch1",
        "attempt": 1,
    }
    return TranslatedPair.model_validate(base | overrides)


def check_question(english_text, vietnamese_text, settings=DEFAULT_SETTINGS, *, glossary=None):
    """Run one field case through check_pair: the case text is the question of a fixed pair."""
    pair = make_pair(
        question_type="observation",
        question_english=english_text or "What is shown?",
        question_vietnamese=vietnamese_text,
        answer_english="Oval.",
        answer_vietnamese="Hình bầu dục.",
    )
    return check_pair(pair, settings, glossary)


def test_check_pair_flags_blank_fields_and_bad_images(tmp_path):
    blank = make_pair().model_copy(update={"answer_vietnamese": "   "})
    assert check_pair(blank, DEFAULT_SETTINGS) == [
        PersistedRuleFlag(rule=TranslationRule.INPUT, details=("empty answer_vietnamese",), field="input")
    ]

    pair = make_pair()
    assert check_pair(pair, DEFAULT_SETTINGS, images_root=tmp_path) == [
        PersistedRuleFlag(rule=TranslationRule.INPUT, details=("missing image img1.jpg",), field="input")
    ]

    bad_image = tmp_path / "img1.jpg"
    bad_image.write_bytes(b"not an image")
    assert check_pair(pair, DEFAULT_SETTINGS, images_root=tmp_path) == [
        PersistedRuleFlag(rule=TranslationRule.INPUT, details=("unreadable image img1.jpg",), field="input")
    ]

    bad_image.unlink()
    fallback_image = tmp_path / "img1"
    fallback_image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    assert check_pair(pair, DEFAULT_SETTINGS, images_root=tmp_path) == []

    # JPEG and WEBP headers are also accepted
    jpeg_pair = make_pair(image_reference="photo.jpg")
    (tmp_path / "photo.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 16)
    assert check_pair(jpeg_pair, DEFAULT_SETTINGS, images_root=tmp_path) == []

    webp_pair = make_pair(image_reference="photo.webp")
    (tmp_path / "photo.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 8)
    assert check_pair(webp_pair, DEFAULT_SETTINGS, images_root=tmp_path) == []


def test_check_pair_separates_question_and_answer_fields_for_numbers_and_english():
    settings = TranslationRuleSettings(english_words=["leaf", "spot", "mildew"], min_english_words=2)
    pair = make_pair(
        question_english="How many of the 3 leaves show symptoms?",
        question_vietnamese="Có bao nhiêu trong 2 lá có triệu chứng leaf?",
        answer_english="Around 2 leaves.",
        answer_vietnamese="Khoảng 2 leaf spot.",
    )
    flags = check_pair(pair, settings)
    assert flags == [
        PersistedRuleFlag(
            rule=TranslationRule.NUMBER_MISMATCH,
            details=("missing 3", "extra 2"),
            field="question",
        ),
        PersistedRuleFlag(
            rule=TranslationRule.LEFTOVER_ENGLISH,
            details=("leaf", "spot"),
            field="answer",
        ),
    ]


def test_check_pair_does_not_flag_scientific_names_as_leftover_english():
    pair = make_pair(
        question_english="Which pathogen causes this?",
        question_vietnamese="Tác nhân nào gây bệnh này?",
        answer_english="Alternaria solani.",
        answer_vietnamese="Nấm Alternaria solani.",
    )
    assert check_pair(pair, DEFAULT_SETTINGS) == []


def test_check_pair_missing_and_added_labels_with_shared_translation_and_warnings():
    glossary = {
        "burned leaf": "cháy lá",
        "leaf blight": "cháy lá",
        "powdery mildew": "phấn trắng",
    }
    pair = make_pair(
        question_english="Does this burned leaf show symptoms?",
        question_vietnamese="Lá này có biểu hiện hình bầu dục không?",
        answer_english="No, leaf blight is absent.",
        answer_vietnamese="Không, không có cháy lá.",
    )
    flags = check_pair(pair, DEFAULT_SETTINGS, glossary=glossary)
    assert flags == [
        PersistedRuleFlag(rule=TranslationRule.MISSING_LABEL, details=("cháy lá",), field="question"),
    ]

    added_pair = make_pair(
        question_english="What shape is this spot?",
        question_vietnamese="Đốm hình bầu dục này có phải phấn trắng không?",
        answer_english="Oval.",
        answer_vietnamese="Hình bầu dục.",
    )
    flags = check_pair(added_pair, DEFAULT_SETTINGS, glossary=glossary)
    assert (
        PersistedRuleFlag(
            rule=TranslationRule.ADDED_LABEL, details=("phấn trắng",), severity="warning", field="question"
        )
        in flags
    )


@pytest.mark.parametrize(
    ("answer_english", "answer_vietnamese", "answer_type", "expected_flagged"),
    [
        ("Yes.", "Có.", None, False),
        ("No.", "Không.", None, False),
        ("Yes, it is infected.", "Đúng, cây bị nhiễm bệnh.", None, False),
        ("No", "Chưa thấy dấu hiệu.", None, False),
        ("Yes.", "Không.", None, True),
        ("Yes.", "Có phải bệnh phấn trắng không?", None, True),
        ("No.", "Có.", None, True),
        ("3", "Có phải 3 không?", "closed", True),
        ("3", "3", "closed", False),
        ("Oval brown spots with yellow halos.", "Đốm nâu hình bầu dục có quầng vàng.", "open", False),
    ],
)
def test_check_pair_answer_type(answer_english, answer_vietnamese, answer_type, expected_flagged):
    pair = make_pair(
        question_type="observation",
        question_english="Is there a spot?",
        question_vietnamese="Có đốm không?",
        answer_english=answer_english,
        answer_vietnamese=answer_vietnamese,
        answer_type=answer_type,
    )
    flags = [flag for flag in check_pair(pair, DEFAULT_SETTINGS) if flag.rule == TranslationRule.ANSWER_TYPE]
    assert bool(flags) is expected_flagged
    if expected_flagged:
        assert flags[0].severity == "blocking"
        assert flags[0].field == "answer"


def test_check_pair_answer_leak_flags_diagnosis_but_protects_comparison():
    glossary = {"powdery mildew": "phấn trắng", "downy mildew": "sương mai"}

    leaked_vi = make_pair(
        question_type="Diagnosis",
        question_english="Which disease is affecting this leaf?",
        question_vietnamese="Lá này bị bệnh phấn trắng phải không?",
    )
    flags = [
        flag
        for flag in check_pair(leaked_vi, DEFAULT_SETTINGS, glossary=glossary)
        if flag.rule == TranslationRule.ANSWER_LEAK
    ]
    assert flags == [PersistedRuleFlag(rule=TranslationRule.ANSWER_LEAK, details=("phấn trắng",), field="question")]

    leaked_en = make_pair(
        question_type="specific disease identification",
        question_english="Identify the disease shown.",
        question_vietnamese="Xác định bệnh powdery mildew này.",
    )
    flags = [
        flag
        for flag in check_pair(leaked_en, DEFAULT_SETTINGS, glossary=glossary)
        if flag.rule == TranslationRule.ANSWER_LEAK
    ]
    assert flags == [PersistedRuleFlag(rule=TranslationRule.ANSWER_LEAK, details=("powdery mildew",), field="question")]

    comparison = make_pair(
        question_type="diagnosis",
        question_english="Is this powdery mildew or downy mildew?",
        question_vietnamese="Đây là bệnh phấn trắng hay sương mai?",
    )
    assert not [
        flag
        for flag in check_pair(comparison, DEFAULT_SETTINGS, glossary=glossary)
        if flag.rule == TranslationRule.ANSWER_LEAK
    ]

    non_diagnosis = make_pair(
        question_type="treatment",
        question_english="How should I treat this leaf?",
        question_vietnamese="Nên điều trị bệnh phấn trắng này thế nào?",
    )
    assert not [
        flag
        for flag in check_pair(non_diagnosis, DEFAULT_SETTINGS, glossary=glossary)
        if flag.rule == TranslationRule.ANSWER_LEAK
    ]


def test_missing_label_ignores_shorter_english_term_covered_by_longer_phrase():
    glossary = {"blight": "cháy lá", "late blight": "mốc sương"}
    pair = make_pair(
        question_english="What disease is this?",
        question_vietnamese="Đây là bệnh gì?",
        answer_english="This is late blight.",
        answer_vietnamese="Đây là bệnh mốc sương.",
        labels={"crop": "tomato", "disease": "late blight", "category": "disease", "severity": "UNKNOWN"},
    )
    assert not [
        flag
        for flag in check_pair(pair, DEFAULT_SETTINGS, glossary=glossary)
        if flag.rule == TranslationRule.MISSING_LABEL
    ]


def test_input_rule_rejects_image_path_escaping_images_root(tmp_path):
    outside = tmp_path / "secret.jpg"
    outside.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 16)
    images_root = tmp_path / "images"
    images_root.mkdir()
    pair = make_pair(image_id="../secret.jpg", image_reference="../secret.jpg")

    flags = check_pair(pair, DEFAULT_SETTINGS, images_root=images_root)

    assert [flag.rule for flag in flags] == [TranslationRule.INPUT]
    assert flags[0].details == ("missing image ../secret.jpg",)
