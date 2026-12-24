"""Application settings from the environment and `.env`, and the pipeline YAML config they point to.

Features import their settings types from here, so this module must not import a feature.
"""

from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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


class StrictConfig(BaseModel):
    """Part of the pipeline YAML file: read-only, and an unknown key is an error."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ProviderConfig(StrictConfig):
    """Connection to one provider, and the settings every role using it starts from."""

    base_url: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)


class RoleModelConfig(StrictConfig):
    """Model of one pipeline role; `model` is "<provider>:<model-id>" and `settings` override the provider's."""

    model: str
    settings: dict[str, Any] = Field(default_factory=dict)


class SourceColumns(StrictConfig):
    """Column names in the English question and answer file."""

    split: str
    question: str
    question_category: str
    answer: str


class TableColumns(StrictConfig):
    """Column names in the exported table, declared in output order."""

    question: str
    question_category: str
    train_pair_count: str
    unique_answer_count: str
    translation: str


class QuestionTableSettings(StrictConfig):
    """The `question_table` section of the pipeline config."""

    source_columns: SourceColumns
    table_columns: TableColumns


class TranslationSettings(StrictConfig):
    """The `translation` section of the pipeline config."""

    glossary_path: Path
    glossary_version: str


class TranslationRuleSettings(StrictConfig):
    """The `translation_rules` section of the pipeline config."""

    # The pattern rejects phrases and capitals, which would never match a lowercased word.
    english_words: frozenset[Annotated[str, StringConstraints(pattern=r"^[a-z]+$")]]


class PipelineConfig(StrictConfig):
    """The whole pipeline YAML file, one field per section."""

    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    models: dict[str, RoleModelConfig] = Field(default_factory=dict)
    question_table: QuestionTableSettings | None = None
    translation: TranslationSettings | None = None
    translation_rules: TranslationRuleSettings | None = None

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
    return PipelineConfig.model_validate({} if config is None else config)


app_config = AppConfig()
