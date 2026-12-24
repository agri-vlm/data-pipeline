import csv
import hashlib
import json
from pathlib import Path

import pytest

from src.app_config import load_pipeline_config
from src.inference.cache import CachedTextModel
from src.inference.llm import ModelSettings
from src.inference.text_model import UnusableResponseError
from src.translation.prompt_template import INSTRUCTIONS, PROMPT_VERSION, SourceSentence
from src.translation.service import TranslationSettings, translate_sentences

MODEL_SETTINGS = ModelSettings(model="demo/model-a", effort="low")
LEAF = SourceSentence("A leaf.")
STEM = SourceSentence("A stem.")
ROOT = SourceSentence("A root.")
GLOSSARY = "english,vietnamese,kind\nblast,bệnh đạo ôn,disease\n"


class ScriptedModel:
    """Answers each call with the next scripted response, then with "bản dịch <call number>"."""

    def __init__(self, *script):
        self.script = list(script)
        self.prompts = []

    def generate(self, prompt, image=None, context=None):
        self.prompts.append(prompt)
        response = self.script.pop(0) if self.script else f"bản dịch {len(self.prompts)}"
        if isinstance(response, Exception):
            raise response
        return response

    @property
    def inputs(self):
        return [json.loads(prompt.splitlines()[-1])["text"] for prompt in self.prompts]


class TranslationRun:
    """One output file, with the glossary it is translated with."""

    def __init__(self, directory: Path):
        self.output_path = directory / "translations.jsonl"
        self.settings = TranslationSettings(
            glossary_path=directory / "glossary.csv",
            glossary_version="g1",
        )
        self.settings.glossary_path.write_text(GLOSSARY, encoding="utf-8")

    def translate(self, model, *sentences, model_settings=MODEL_SETTINGS, **versions):
        settings = self.settings.model_copy(update=versions)
        translate_sentences(model, model_settings, sentences, self.output_path, settings)
        return self.rows()

    def rows(self):
        return [json.loads(line) for line in self.output_path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def run(tmp_path):
    return TranslationRun(tmp_path)


def outcomes(rows):
    return [(row["source_text"], row["status"], row["translation"]) for row in rows]


def test_row_records_the_translation_and_what_produced_it(run):
    rows = run.translate(ScriptedModel(" Do virus.\n"), SourceSentence("Virus.", "What causes this?"))

    assert rows == [
        {
            "source_text": "Virus.",
            "example_question": "What causes this?",
            "translation": "Do virus.",
            "status": "translated",
            "reason": None,
            "model": "demo/model-a",
            "effort": "low",
            "base_url": None,
            "prompt_version": PROMPT_VERSION,
            "prompt_sha256": hashlib.sha256(INSTRUCTIONS.encode()).hexdigest(),
            "glossary_version": "g1",
            "glossary_sha256": hashlib.sha256("disease: blast = bệnh đạo ôn".encode()).hexdigest(),
        }
    ]


def test_identical_sentences_reach_the_model_once(run):
    model = ScriptedModel()

    rows = run.translate(model, LEAF, STEM, SourceSentence("A leaf."), LEAF)

    assert model.inputs == ["A leaf.", "A stem."]
    assert len(rows) == 2


def test_same_text_with_another_example_question_is_translated_separately(run):
    sentences = [SourceSentence("Virus."), SourceSentence("Virus.", "What is it?"), SourceSentence("Virus.", "Why?")]

    assert len(run.translate(ScriptedModel(), *sentences)) == 3
    model = ScriptedModel()
    run.translate(model, *sentences)
    assert model.prompts == []


@pytest.mark.parametrize("bad_response", ["", " \n", UnusableResponseError("cut off")])
def test_unusable_response_is_retried_once(run, bad_response):
    model = ScriptedModel(bad_response, "Một chiếc lá.")

    assert outcomes(run.translate(model, LEAF)) == [("A leaf.", "translated", "Một chiếc lá.")]
    assert len(model.prompts) == 2


def test_retry_reaches_the_model_behind_the_cache(run):
    model = ScriptedModel(UnusableResponseError("cut off"), "Một chiếc lá.")

    rows = run.translate(CachedTextModel(model, MODEL_SETTINGS), LEAF)

    assert outcomes(rows) == [("A leaf.", "translated", "Một chiếc lá.")]


@pytest.mark.parametrize(
    ("bad_response", "reason"),
    [pytest.param("", "the response is blank", id="blank"), (UnusableResponseError("cut off"), "cut off")],
)
def test_second_unusable_response_is_recorded_and_the_run_continues(run, bad_response, reason):
    model = ScriptedModel(bad_response, bad_response)

    rows = run.translate(model, LEAF, STEM, LEAF)

    assert outcomes(rows) == [("A leaf.", "failed", None), ("A stem.", "translated", "bản dịch 3")]
    assert rows[0]["reason"] == reason
    assert len(model.prompts) == 3


def test_next_run_translates_only_missing_and_failed_sentences(run):
    first_rows = run.translate(ScriptedModel("Một chiếc lá.", "", ""), LEAF, STEM)
    model = ScriptedModel()

    rows = run.translate(model, LEAF, STEM, ROOT)

    assert model.inputs == ["A stem.", "A root."]
    assert rows[:2] == first_rows
    assert outcomes(rows[2:]) == [("A stem.", "translated", "bản dịch 1"), ("A root.", "translated", "bản dịch 2")]


@pytest.mark.parametrize("bytes_lost", [1, 2, 60])
def test_cut_off_last_line_is_replaced_on_the_next_run(run, bytes_lost):
    run.translate(ScriptedModel(), LEAF, STEM)
    content = run.output_path.read_bytes()
    run.output_path.write_bytes(content[:-bytes_lost])
    model = ScriptedModel()

    rows = run.translate(model, LEAF, STEM)

    assert model.inputs == ["A stem."]
    assert outcomes(rows) == [("A leaf.", "translated", "bản dịch 1"), ("A stem.", "translated", "bản dịch 1")]


def test_last_line_cut_inside_a_character_does_not_break_the_next_run(run):
    run.output_path.write_bytes('{"source_text": "ệ'.encode()[:-1])

    assert outcomes(run.translate(ScriptedModel(), LEAF)) == [("A leaf.", "translated", "bản dịch 1")]


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"model_settings": ModelSettings(model="demo/model-b", effort="low")}, id="model"),
        pytest.param({"model_settings": ModelSettings(model="demo/model-a", effort="high")}, id="effort"),
        pytest.param(
            {"model_settings": MODEL_SETTINGS.model_copy(update={"base_url": "https://example.com"})}, id="base_url"
        ),
        pytest.param({"glossary_version": "g2"}, id="glossary"),
    ],
)
def test_changed_model_or_glossary_version_translates_again(run, change):
    run.translate(ScriptedModel("bản cũ"), LEAF)

    rows = run.translate(ScriptedModel("bản mới"), LEAF, **change)

    assert [row["translation"] for row in rows] == ["bản cũ", "bản mới"]


def test_changed_prompt_version_translates_again(run, monkeypatch):
    run.translate(ScriptedModel("bản cũ"), LEAF)
    monkeypatch.setattr("src.translation.service.PROMPT_VERSION", "next")

    rows = run.translate(ScriptedModel("bản mới"), LEAF)

    assert [(row["prompt_version"], row["translation"]) for row in rows] == [
        (PROMPT_VERSION, "bản cũ"),
        ("next", "bản mới"),
    ]


def test_changed_prompt_under_the_same_version_stops_before_any_call(run, monkeypatch):
    run.translate(ScriptedModel(), LEAF)
    monkeypatch.setattr("src.translation.service.INSTRUCTIONS", "Translate differently.")
    model = ScriptedModel()

    with pytest.raises(ValueError, match="bump the prompt version"):
        run.translate(model, LEAF, STEM)

    assert model.prompts == []


def test_changed_glossary_under_the_same_version_stops_before_any_call(run):
    run.translate(ScriptedModel("", ""), LEAF)
    run.settings.glossary_path.write_text(GLOSSARY.replace("đạo ôn", "cháy lá"), encoding="utf-8")
    model = ScriptedModel()

    with pytest.raises(ValueError, match="bump the glossary version"):
        run.translate(model, LEAF, STEM)

    assert model.prompts == []
    assert len(run.translate(model, LEAF, glossary_version="g2")) == 2


def test_glossary_saved_again_by_excel_keeps_the_translations(run):
    run.translate(ScriptedModel(), LEAF)
    run.settings.glossary_path.write_bytes(GLOSSARY.replace("\n", "\r\n").encode("utf-8-sig"))
    model = ScriptedModel()

    run.translate(model, LEAF)

    assert model.prompts == []


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("english,vietnamese,kind\nblast,,disease\n", id="blank_cell"),
        pytest.param("english,vietnamese,kind\nblast,bệnh đạo ôn\n", id="short_row"),
        pytest.param(GLOSSARY.replace(",", ";"), id="semicolons"),
    ],
)
def test_incomplete_glossary_row_stops_before_any_call(run, content):
    run.settings.glossary_path.write_text(content, encoding="utf-8")
    model = ScriptedModel()

    with pytest.raises(ValueError, match="glossary.csv line 2"):
        run.translate(model, LEAF)

    assert model.prompts == []


def test_changed_priority_keeps_the_translations(run):
    run.translate(ScriptedModel(), LEAF)
    model = ScriptedModel()

    run.translate(model, LEAF, model_settings=MODEL_SETTINGS.model_copy(update={"priority": "flex"}))

    assert model.prompts == []


# A plain RuntimeError is what the OpenAI adapter raises when the provider itself fails.
@pytest.mark.parametrize("error", [PermissionError("wrong key"), RuntimeError("provider failed")])
def test_provider_error_stops_the_run_and_keeps_earlier_rows(run, error):
    model = ScriptedModel("Một chiếc lá.", error)

    with pytest.raises(type(error), match=str(error)):
        run.translate(model, LEAF, STEM, ROOT)

    assert outcomes(run.rows()) == [("A leaf.", "translated", "Một chiếc lá.")]
    assert len(model.prompts) == 2


def test_each_row_is_on_disk_before_the_next_call(run):
    class ObservingModel(ScriptedModel):
        def generate(self, prompt, image=None, context=None):
            saved_counts.append(len(run.rows()))
            return super().generate(prompt)

    saved_counts = []
    run.translate(ObservingModel(), LEAF, STEM, ROOT)

    assert saved_counts == [0, 1, 2]


def test_default_config_names_a_readable_glossary(tmp_path):
    settings = load_pipeline_config(Path("configs/default.yaml")).translation
    model = ScriptedModel()

    translate_sentences(model, MODEL_SETTINGS, [LEAF], tmp_path / "out.jsonl", settings)

    with settings.glossary_path.open(encoding="utf-8-sig", newline="") as file:
        terms = [row["english"] for row in csv.DictReader(file)]
    assert len(terms) == len(set(terms))
    assert "disease: late blight = bệnh mốc sương" in model.prompts[0].splitlines()
