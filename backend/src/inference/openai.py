"""OpenAI adapter of `TextModel`, on the Responses API of the official SDK."""

import base64
import mimetypes
from pathlib import Path

from openai import OpenAI
from openai.types.responses.service_tier import ServiceTier
from openai.types.shared import ReasoningEffort
from pydantic import SecretStr, TypeAdapter

from src.inference.llm import ModelSettings
from src.inference.text_model import CallContext

IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")


class OpenAITextModel:
    """A `TextModel` that calls one OpenAI model. The SDK client retries temporary failures."""

    def __init__(self, client: OpenAI, model_id: str, settings: ModelSettings) -> None:
        self._client = client
        self._request = {"model": model_id}
        if settings.effort is not None:
            self._request["reasoning"] = {"effort": settings.effort}
        if settings.priority is not None:
            self._request["service_tier"] = settings.priority

    def generate(self, prompt: str, image: Path | None = None, context: CallContext | None = None) -> str:
        """Returns the text the model writes for the prompt.

        Args:
            prompt: Text sent to the model.
            image: PNG, JPEG, WEBP or GIF file sent with the prompt.
            context: Not sent to OpenAI; the cache uses it.

        Returns:
            The complete response text.

        Raises:
            ValueError: The image type is not supported.
            RuntimeError: The response is incomplete or has no text, for example after a refusal.
            openai.OpenAIError: The API call failed.
        """
        content = [{"type": "input_text", "text": prompt}]
        if image is not None:
            content.append({"type": "input_image", "detail": "auto", "image_url": self._data_url(image)})
        response = self._client.responses.create(
            **self._request,
            input=[{"role": "user", "content": content}],
            # OpenAI otherwise keeps every response for at least 30 days.
            store=False,
        )
        # Raising keeps a partial or empty translation out of the cache.
        if response.status != "completed":
            reason = response.incomplete_details.reason if response.incomplete_details else response.error
            raise RuntimeError(f"OpenAI response {response.id} is {response.status}: {reason}")
        if not response.output_text:
            raise RuntimeError(f"OpenAI response {response.id} has no text")
        return response.output_text

    @staticmethod
    def _data_url(image: Path) -> str:
        image_type, _ = mimetypes.guess_type(image.name)
        if image_type not in IMAGE_TYPES:
            raise ValueError(f"unsupported image type: {image}")
        return f"data:{image_type};base64,{base64.b64encode(image.read_bytes()).decode()}"


def build_openai_model(model_id: str, settings: ModelSettings, api_key: SecretStr | None) -> OpenAITextModel:
    """Builds the adapter for one model.

    Raises:
        ValueError: The API key is missing, or `effort` or `priority` is not a value OpenAI knows.
    """
    if not api_key:
        raise ValueError("OPENAI_API_KEY is not set")
    TypeAdapter(ReasoningEffort).validate_python(settings.effort)
    TypeAdapter(ServiceTier).validate_python(settings.priority)
    client = OpenAI(api_key=api_key.get_secret_value(), base_url=settings.base_url)
    return OpenAITextModel(client, model_id, settings)
