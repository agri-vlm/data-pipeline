"""Application settings from the environment and `.env`, and the pipeline YAML config they point to.

Each section model lives in the module that uses it. That module receives its section as an argument and must not import
this one, which would be a circular import.
"""

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.calibration.schema import CalibrationSettings
from src.inference.model_factory import ProviderConfig, RoleModelConfig
from src.translation.glossary import GlossarySettings
from src.translation.question_table import QuestionTableSettings
from src.translation.schema import TranslationSettings
from src.validation.rules import TranslationRuleSettings
from src.validation.schema import ValidationSettings


class LogSettings(BaseModel):
    level: str = "INFO"


class PipelineSettings(BaseModel):
    config_path: Path = Path("configs/default.yaml")
    data_dir: Path = Path("data")


class OpenAISettings(BaseModel):
    api_key: SecretStr | None = None


class AppConfig(BaseSettings):
    app_title: str = "data-pipeline"
    log: LogSettings = Field(default_factory=LogSettings)
    pipeline: PipelineSettings = Field(default_factory=PipelineSettings)
    openai: OpenAISettings = Field(default_factory=OpenAISettings)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_nested_delimiter="_",
        env_nested_max_split=1,
        extra="ignore",
    )


class PipelineConfig(BaseModel):
    """The whole pipeline YAML file, one field per section."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    models: dict[str, RoleModelConfig] = Field(default_factory=dict)
    glossary: GlossarySettings | None = None
    question_table: QuestionTableSettings | None = None
    translation: TranslationSettings | None = None
    translation_rules: TranslationRuleSettings | None = None
    validation: ValidationSettings | None = None
    calibration: CalibrationSettings | None = None

    @field_validator("models", mode="before")
    @classmethod
    def _read_blank_models_as_empty(cls, value: Any) -> Any:
        # YAML reads a `models:` key whose entries are all commented out as null.
        return {} if value is None else value


def load_pipeline_config(config_path: Path) -> PipelineConfig:
    """Reads and validates the pipeline YAML file; an empty file gives the defaults.

    Raises:
        ValueError: The file has an unknown section or an invalid value; the message names its location.
    """
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    pipeline = PipelineConfig.model_validate({} if config is None else config)
    directory = config_path.resolve().parent
    updates = {}
    if glossary := pipeline.glossary:
        updates["glossary"] = glossary.model_copy(update={"path": directory / glossary.path})
    if translation := pipeline.translation:
        updates["translation"] = translation.model_copy(update={"source": directory / translation.source})
    if (validation := pipeline.validation) and validation.images_root is not None:
        updates["validation"] = validation.model_copy(update={"images_root": directory / validation.images_root})
    return pipeline.model_copy(update=updates)


app_config = AppConfig()
