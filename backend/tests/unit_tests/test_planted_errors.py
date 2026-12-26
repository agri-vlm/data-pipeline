import unicodedata
from collections import Counter

import pytest

from src.calibration.planted_errors import PlantedErrorKind, plant_errors
from src.translation.schema import TranslatedPair

GLOSSARY = {"rice blast": "đạo ôn", "brown spot": "đốm nâu", "rice": "lúa", "corn": "ngô"}


def pair(pair_id: str = "pair-1", *, crop="rice", disease="rice blast", **texts) -> TranslatedPair:
    fields = {
        "question_english": "Describe the leaf.",
        "answer_english": "It has lesions.",
        "question_vietnamese": "Hãy mô tả chiếc lá.",
        "answer_vietnamese": "Lá có vết bệnh.",
    }
    return TranslatedPair(
        pair_id=pair_id,
        image_id="image-1",
        image_reference="image-1.jpg",
        group_id="leaf-1",
        split="train",
        question_type="description",
        labels={"crop": crop, "disease": disease, "category": "fungal", "severity": "mild"},
        run_id="run-1",
        batch_id="batch-1",
        attempt=1,
        **(fields | texts),
    )


def plant_one(source: TranslatedPair, kind: PlantedErrorKind, *, extra=()) -> TranslatedPair:
    """Plant errors until a seed picks `kind` for `source`, then return that copy."""
    for seed in range(50):
        for error in plant_errors([source, *extra], GLOSSARY, seed=seed):
            if error.pair.pair_id == source.pair_id and error.kind is kind:
                return error.pair
    pytest.fail(f"no seed planted {kind}")


def planted_kinds(source: TranslatedPair, *, extra=()) -> set[PlantedErrorKind]:
    return {
        error.kind
        for seed in range(50)
        for error in plant_errors([source, *extra], GLOSSARY, seed=seed)
        if error.pair.pair_id == source.pair_id
    }


def test_added_detail_extends_only_the_vietnamese_answer():
    source = pair()

    planted = plant_one(source, PlantedErrorKind.ADDED_DETAIL)

    assert planted.answer_vietnamese.startswith("Lá có vết bệnh. ")
    assert planted.model_dump(exclude={"answer_vietnamese"}) == source.model_dump(exclude={"answer_vietnamese"})


def test_a_plain_pair_takes_only_an_added_detail():
    assert planted_kinds(pair()) == {PlantedErrorKind.ADDED_DETAIL}


@pytest.mark.parametrize(
    ("vietnamese", "changed"),
    [
        pytest.param("Có 3 vết.", "Có 4 vết.", id="integer"),
        pytest.param("Vết rộng 2,9 mm.", "Vết rộng 2,10 mm.", id="decimal"),
    ],
)
def test_changed_number_alters_one_number(vietnamese, changed):
    planted = plant_one(pair(answer_vietnamese=vietnamese), PlantedErrorKind.CHANGED_NUMBER)

    assert planted.answer_vietnamese == changed


def test_wrong_label_names_the_disease_of_another_pair():
    source = pair(answer_vietnamese="Đạo ôn gây hại.")
    other = pair("pair-2", disease="brown spot")

    planted = plant_one(source, PlantedErrorKind.WRONG_LABEL, extra=[other])

    assert planted.answer_vietnamese == "Đốm nâu gây hại."


def test_wrong_label_finds_decomposed_vietnamese_text():
    source = pair(question_vietnamese=unicodedata.normalize("NFD", "Cây lúa này ra sao?"))
    other = pair("pair-2", crop="corn")

    planted = plant_one(source, PlantedErrorKind.WRONG_LABEL, extra=[other])

    assert planted.question_vietnamese == "Cây ngô này ra sao?"


@pytest.mark.parametrize(
    ("english", "vietnamese", "changed"),
    [
        pytest.param("The leaf is not healthy.", "Lá không khỏe.", "Lá khỏe.", id="inside"),
        pytest.param("No lesions are visible.", "Không thấy vết bệnh.", "Thấy vết bệnh.", id="first_word"),
        pytest.param("It isn't ripe.", "Quả chưa chín.", "Quả chín.", id="not_yet"),
    ],
)
def test_lost_negation_removes_the_negating_word(english, vietnamese, changed):
    source = pair(answer_english=english, answer_vietnamese=vietnamese)

    assert plant_one(source, PlantedErrorKind.LOST_NEGATION).answer_vietnamese == changed


@pytest.mark.parametrize(
    ("english", "vietnamese"),
    [
        pytest.param("Is it healthy?", "Lá có khỏe không?", id="question_particle"),
        pytest.param("The air is humid.", "Không khí ẩm.", id="not_a_negation_in_english"),
        pytest.param("No air flows.", "Không khí đứng yên.", id="air"),
        pytest.param("No, it is healthy.", "Không, lá khỏe.", id="reply_word"),
    ],
)
def test_lost_negation_is_skipped_without_a_removable_negation(english, vietnamese):
    source = pair(answer_english=english, answer_vietnamese=vietnamese)

    assert planted_kinds(source) == {PlantedErrorKind.ADDED_DETAIL}


def test_answer_leak_puts_the_disease_into_the_question():
    source = pair(
        question_english="Which disease is this?",
        question_vietnamese="Đây là bệnh gì?",
        answer_vietnamese="Bệnh đạo ôn.",
    )

    planted = plant_one(source, PlantedErrorKind.ANSWER_LEAK)

    assert planted.question_vietnamese == "Đây là bệnh gì (đạo ôn)?"
    assert planted.answer_vietnamese == source.answer_vietnamese


def test_answer_leak_is_skipped_when_the_english_question_names_the_disease():
    source = pair(
        question_english="Is this rice blast?",
        question_vietnamese="Đây có phải bệnh này?",
        answer_vietnamese="Đúng, đạo ôn.",
    )

    assert PlantedErrorKind.ANSWER_LEAK not in planted_kinds(source)


def test_each_pair_gets_one_error_and_kinds_are_balanced():
    pairs = [
        pair(f"pair-{number}", answer_english="There are not 3 lesions.", answer_vietnamese="Không có 3 vết.")
        for number in range(9)
    ]

    planted = plant_errors(pairs, GLOSSARY, seed=3)

    assert [error.pair.pair_id for error in planted] == [source.pair_id for source in pairs]
    assert Counter(error.kind for error in planted) == {
        PlantedErrorKind.ADDED_DETAIL: 3,
        PlantedErrorKind.CHANGED_NUMBER: 3,
        PlantedErrorKind.LOST_NEGATION: 3,
    }
    for source, error in zip(pairs, planted, strict=True):
        assert error.pair.answer_vietnamese != source.answer_vietnamese
        assert error.pair.answer_english == source.answer_english


def test_the_seed_decides_the_errors():
    pairs = [pair(f"pair-{number}", answer_vietnamese=f"Có {number} vết.") for number in range(10)]

    assert plant_errors(pairs, GLOSSARY, seed=1) == plant_errors(pairs, GLOSSARY, seed=1)
    assert plant_errors(pairs, GLOSSARY, seed=1) != plant_errors(pairs, GLOSSARY, seed=2)
