"""Translates English questions and answers into Vietnamese and saves each result as soon as it is known.

Planned: load the Phase 1 pairs with their group and split IDs, and write the run batch.
"""

import csv
import hashlib
import json
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic_ai.direct import model_request
from pydantic_ai.messages import ModelRequest
from pydantic_ai.models import Model

from src.translation.prompt_template import INSTRUCTIONS, PROMPT_VERSION, SourceSentence, build_translation_prompt

logger = logging.getLogger(__name__)


class TranslationSettings(BaseModel):
    """The `translation` section of the pipeline config."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    glossary_path: Path
    glossary_version: str


async def translate_sentences(
    model: Model,
    sentences: Iterable[SourceSentence],
    output_path: Path,
    settings: TranslationSettings,
) -> None:
    """Translates each distinct sentence once and appends one JSON line per result to `output_path`.

    Sentences that the file already holds as `translated` by the same model settings, prompt version and glossary
    version are skipped, so an interrupted run continues where it stopped. A sentence without a usable response after
    one retry is saved as `failed`, and a later run tries it again.

    Args:
        model: Translation model; its name, address and settings are recorded with each result.
        sentences: Texts to translate; identical items are translated once.
        output_path: JSONL file to create or continue, in an existing directory.
        settings: File and version of the glossary.

    Raises:
        ValueError: The glossary has an incomplete row, a complete line of `output_path` is not valid JSON, or the
            prompt or glossary changed without a new version.
        RuntimeError: The provider reports that it failed to produce a response. Like any error of the model call, such
            as a rejected key, it stops the run; saved results stay in the file.
    """
    glossary = _read_glossary(settings.glossary_path)
    run_fields = {
        "model": model.model_id,
        "base_url": model.base_url,
        # The service tier changes the speed and price of a call, not its output.
        "model_settings": {name: value for name, value in (model.settings or {}).items() if name != "service_tier"},
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": _sha256(INSTRUCTIONS),
        "glossary_version": settings.glossary_version,
        "glossary_sha256": _sha256(glossary),
    }
    saved_rows = _read_saved_rows(output_path)
    _check_versions(saved_rows, run_fields)
    _remove_cut_off_line(output_path)
    translated = {
        SourceSentence(row["source_text"], row["example_question"])
        for row in saved_rows
        if row["status"] == "translated" and run_fields.items() <= row.items()
    }
    pending = [sentence for sentence in dict.fromkeys(sentences) if sentence not in translated]
    logger.info("translating %d sentences into %s", len(pending), output_path)

    with output_path.open("a", encoding="utf-8", newline="\n") as file:
        for sentence in pending:
            translation, reason = await _translate_with_retry(model, build_translation_prompt(glossary, sentence))
            if translation is None:
                logger.warning("a sentence failed: %s", reason)
            row = {
                "source_text": sentence.text,
                "example_question": sentence.example_question,
                "translation": translation,
                "status": "failed" if translation is None else "translated",
                "reason": reason,
                **run_fields,
            }
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
            file.flush()


def _read_glossary(glossary_path: Path) -> str:
    """Returns the glossary with one "kind: english = vietnamese" line per term.

    Raises:
        ValueError: A row has no value in one of the three columns.
    """
    lines = []
    # Excel writes a BOM.
    with glossary_path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        for row in reader:
            if not (row.get("english") and row.get("vietnamese") and row.get("kind")):
                raise ValueError(f"{glossary_path} line {reader.line_num} needs english, vietnamese and kind")
            lines.append(f"{row['kind']}: {row['english']} = {row['vietnamese']}")
    return "\n".join(lines)


def _sha256(text: str) -> str:
    """Returns the lowercase hexadecimal SHA-256 digest of `text`."""
    return hashlib.sha256(text.encode()).hexdigest()


def _read_saved_rows(output_path: Path) -> list[dict[str, Any]]:
    """Returns the saved rows, without a last line that a crash cut off."""
    if not output_path.exists():
        return []
    with output_path.open("rb") as file:
        return [json.loads(line) for line in file if line.endswith(b"\n")]


def _check_versions(rows: list[dict[str, Any]], run_fields: dict[str, Any]) -> None:
    """Raises ValueError when a row has the prompt or glossary version of this run but other content."""
    for row in rows:
        for name in ("prompt", "glossary"):
            version = run_fields[f"{name}_version"]
            if row[f"{name}_version"] == version and row[f"{name}_sha256"] != run_fields[f"{name}_sha256"]:
                raise ValueError(f"the {name} changed but its version is still '{version}'; bump the {name} version")


def _remove_cut_off_line(output_path: Path) -> None:
    """Removes a last line that a crash cut off, so that the next row starts on its own line."""
    if not output_path.exists():
        return
    content = output_path.read_bytes()
    complete_size = content.rfind(b"\n") + 1
    if complete_size < len(content):
        logger.warning("removing an incomplete last line from %s", output_path)
        with output_path.open("r+b") as file:
            file.truncate(complete_size)


async def _translate_with_retry(model: Model, prompt: str) -> tuple[str | None, str | None]:
    """Returns the translation, or None and the reason when two attempts give no usable response.

    Raises:
        RuntimeError: The provider reports that it failed to produce a response.
    """
    reason = None
    for _ in range(2):
        response = await model_request(model, [ModelRequest.user_text_prompt(prompt)])
        # Pydantic AI raises most provider errors, but returns cancelled and cut-off responses.
        if response.finish_reason == "error":
            raise RuntimeError(f"the provider failed to produce response {response.provider_response_id}")
        translation = (response.text or "").strip()
        if response.finish_reason == "stop" and translation:
            return translation, None
        reason = "the response is blank" if response.finish_reason == "stop" else f"stopped by {response.finish_reason}"
    return None, reason
