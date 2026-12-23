"""Fake model provider: the external boundary that real provider adapters will sit behind."""

from pathlib import Path

import pytest


class FakeTextModel:
    def __init__(self, model_id: str):
        self.model_id = model_id
        self.calls = []
        self.error = None

    def generate(self, prompt: str, image: Path | None = None, context=None) -> str:
        self.calls.append((prompt, image, context))
        if self.error:
            error, self.error = self.error, None
            raise error
        return f"{self.model_id} response {len(self.calls)}"


class FakeProvider:
    """Builds fake models and records what it was asked to build. It does not support `priority`."""

    def __init__(self):
        self.built = []

    def __call__(self, model_id: str, settings, api_key=None) -> FakeTextModel:
        if settings.priority is not None:
            raise ValueError("priority is not supported")
        self.built.append((model_id, settings))
        return FakeTextModel(model_id)


@pytest.fixture
def text_model() -> FakeTextModel:
    return FakeTextModel("model-a")


@pytest.fixture
def demo_provider(monkeypatch) -> FakeProvider:
    # Imported here so that tests unrelated to inference do not depend on it.
    from src.inference.factory import PROVIDERS

    provider = FakeProvider()
    monkeypatch.setitem(PROVIDERS, "demo", provider)
    return provider
