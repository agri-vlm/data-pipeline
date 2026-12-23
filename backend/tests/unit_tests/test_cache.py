from dataclasses import replace

import pytest

from src.inference.cache import CachedTextModel
from src.inference.llm import ModelSettings
from src.inference.text_model import CallContext

SETTINGS = ModelSettings(model="demo/model-a")
CONTEXT = CallContext(sample_id="sample-1", prompt_version="v1", glossary_version="v1", rules_version="v1")


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "leaf.jpg"
    path.write_bytes(b"first leaf")
    return path


@pytest.fixture
def cached_model(text_model):
    return CachedTextModel(text_model, SETTINGS)


def test_model_receives_prompt_image_and_context_unchanged(cached_model, text_model, image):
    response = cached_model.generate("Translate this", image, CONTEXT)

    assert response == "model-a response 1"
    assert text_model.calls == [("Translate this", image, CONTEXT)]


def test_identical_call_is_served_from_cache(cached_model, image):
    cached_model.generate("Translate this", image, CONTEXT)

    assert cached_model.generate("Translate this", image, CONTEXT) == "model-a response 1"


def test_same_image_bytes_at_another_path_are_served_from_cache(cached_model, image, tmp_path):
    copy = tmp_path / "copy.jpg"
    copy.write_bytes(b"first leaf")
    cached_model.generate("Translate this", image, CONTEXT)

    assert cached_model.generate("Translate this", copy, CONTEXT) == "model-a response 1"


def test_new_image_bytes_at_the_same_path_reach_the_model(cached_model, image):
    cached_model.generate("Translate this", image, CONTEXT)
    image.write_bytes(b"second leaf")

    assert cached_model.generate("Translate this", image, CONTEXT) == "model-a response 2"


@pytest.mark.parametrize(
    ("prompt", "context"),
    [
        pytest.param("Judge this", CONTEXT, id="prompt"),
        pytest.param("Translate this", replace(CONTEXT, sample_id="sample-2"), id="sample_id"),
        pytest.param("Translate this", replace(CONTEXT, prompt_version="v2"), id="prompt_version"),
        pytest.param("Translate this", replace(CONTEXT, glossary_version="v2"), id="glossary_version"),
        pytest.param("Translate this", replace(CONTEXT, rules_version="v2"), id="rules_version"),
        pytest.param("Translate this", replace(CONTEXT, image_hash="abc123"), id="image_hash"),
        pytest.param("Translate this", None, id="no_context"),
    ],
)
def test_changed_prompt_or_context_reaches_the_model(cached_model, prompt, context):
    cached_model.generate("Translate this", context=CONTEXT)

    assert cached_model.generate(prompt, context=context) == "model-a response 2"


def test_call_without_the_image_reaches_the_model(cached_model, image):
    cached_model.generate("Translate this", image)

    assert cached_model.generate("Translate this") == "model-a response 2"


def test_changed_settings_reach_the_model(text_model):
    CachedTextModel(text_model, ModelSettings(model="demo/model-a", effort="low")).generate("Translate this")
    changed = CachedTextModel(text_model, ModelSettings(model="demo/model-a", effort="high"))

    assert changed.generate("Translate this") == "model-a response 2"


def test_failed_call_is_retried_on_the_next_call(cached_model, text_model):
    text_model.error = RuntimeError("provider unavailable")
    with pytest.raises(RuntimeError, match="provider unavailable"):
        cached_model.generate("Translate this")

    assert cached_model.generate("Translate this") == "model-a response 2"
