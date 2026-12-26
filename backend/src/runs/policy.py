"""Stable identities for the settings and models used in a run."""

import hashlib
import json
from dataclasses import dataclass

from pydantic_ai.models import Model

from src.validation.rules import TranslationRuleSettings


@dataclass(frozen=True)
class ActivePolicy:
    version: str
    glossary_sha256: str


def hash_json(value: object) -> str:
    """Hash settings independently of dictionary key order."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def describe_model(model: Model) -> dict[str, str]:
    """Record the provider, model and settings used for inference."""
    return {"model": model.model_name, "provider": model.system, "settings_sha256": hash_json(model.settings)}


def describe_rules(settings: TranslationRuleSettings) -> dict[str, object]:
    """Keep sets of rule values in a stable order for policy comparisons."""
    return {
        name: sorted(value) if isinstance(value, list) else value
        for name, value in settings.model_dump(mode="json").items()
    }
