"""In-memory cache of model responses, so an identical call reaches the model once per process."""

import hashlib
from pathlib import Path

from src.inference.llm import ModelSettings
from src.inference.text_model import CallContext, TextModel


class CachedTextModel:
    """A `TextModel` that reuses the response of an earlier successful call with the same inputs."""

    def __init__(self, model: TextModel, settings: ModelSettings) -> None:
        self._model = model
        self._settings = settings
        self._responses: dict[tuple[ModelSettings, str, str | None, CallContext | None], str] = {}

    def generate(self, prompt: str, image: Path | None = None, context: CallContext | None = None) -> str:
        """Returns the cached response, calling the wrapped model on the first request.

        Args:
            prompt: Text sent to the model.
            image: Image sent with the prompt; identified by its content, not its path.
            context: Sample and version identifiers of the call.

        Returns:
            The model's response.
        """
        image_digest = hashlib.sha256(image.read_bytes()).hexdigest() if image else None
        key = (self._settings, prompt, image_digest, context)
        if key not in self._responses:
            self._responses[key] = self._model.generate(prompt, image, context)
        return self._responses[key]
