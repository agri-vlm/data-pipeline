import pytest
from pydantic import ValidationError

from src.inference.factory import build_text_model
from src.inference.llm import ModelSettings


def test_settings_are_immutable_and_hashable():
    settings = ModelSettings(model="demo/model-a")

    with pytest.raises(ValidationError):
        settings.effort = "high"
    assert hash(settings) == hash(ModelSettings(model="demo/model-a"))


def test_model_name_splits_at_the_first_slash(demo_provider):
    settings = ModelSettings(model="demo/team/model-a", base_url="http://localhost:9000")

    build_text_model(settings, {})

    assert demo_provider.built == [("team/model-a", settings)]


def test_built_model_is_cached(demo_provider):
    model = build_text_model(ModelSettings(model="demo/model-a"), {})
    model.generate("Translate this")

    assert model.generate("Translate this") == "model-a response 1"


@pytest.mark.parametrize("name", ["", "model-a", "demo", "/model-a", "demo/", "unknown/model-a"])
def test_unusable_model_name_is_rejected(demo_provider, name):
    with pytest.raises(ValueError):
        build_text_model(ModelSettings(model=name), {})
