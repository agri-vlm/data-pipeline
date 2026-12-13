"""Interface of a model that turns a prompt (and optional image) into text; translation, judging, and Jev call it."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class CallContext:
    sample_id: str
    prompt_version: str
    glossary_version: str
    rules_version: str
    image_hash: str | None = None


class TextModel(Protocol):
    def generate(
        self,
        prompt: str,
        image: Path | None = None,
        context: CallContext | None = None,
    ) -> str: ...
