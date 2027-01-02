"""Load the shared application and pipeline YAML. Keep credentials in the environment."""

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.audits.schema import AuditSettings
from src.calibration.schema import CalibrationSettings
from src.curation.settings import CurationSettings
from src.inference.metered_model import ModelPrice
from src.inference.model_factory import ProviderConfig, RoleModelConfig
from src.reviews.schema import ReviewPriorities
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
    """Select the YAML file and supply credentials and defaults for older files."""

    app_title: str = "data-pipeline"
    log: LogSettings = Field(default_factory=LogSettings)
    pipeline: PipelineSettings = Field(default_factory=PipelineSettings)
    review_database_url: SecretStr | None = None
    openai: OpenAISettings = Field(default_factory=OpenAISettings)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_nested_delimiter="_",
        env_nested_max_split=1,
        extra="ignore",
    )


app_config = AppConfig()


class AppSettings(BaseModel):
    """Use the existing environment values for fields omitted from the YAML."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    title: str = Field(default_factory=lambda: app_config.app_title, min_length=1)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default_factory=lambda: app_config.log.level
    )
    data_dir: Path = Field(default_factory=lambda: app_config.pipeline.data_dir)


class ProviderBatchesSettings(BaseModel):
    """Price ratio and poll interval of provider batch delivery."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    price_ratio: float = Field(default=0.5, gt=0, le=1)
    poll_seconds: float = Field(default=60, gt=0)


class PipelineConfig(BaseModel):
    """The whole pipeline YAML file, one field per section."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    app: AppSettings = Field(default_factory=AppSettings)
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    models: dict[str, RoleModelConfig] = Field(default_factory=dict)
    model_options: dict[str, RoleModelConfig] = Field(default_factory=dict)
    prices: dict[str, ModelPrice] = Field(default_factory=dict)
    glossary: GlossarySettings | None = None
    question_table: QuestionTableSettings | None = None
    translation: TranslationSettings | None = None
    translation_rules: TranslationRuleSettings | None = None
    validation: ValidationSettings | None = None
    review_priorities: ReviewPriorities = Field(default_factory=ReviewPriorities)
    provider_batches: ProviderBatchesSettings = Field(default_factory=ProviderBatchesSettings)
    calibration: CalibrationSettings | None = None
    audit: AuditSettings | None = None
    curation: CurationSettings | None = None

    @field_validator("models", "model_options", mode="before")
    @classmethod
    def _read_blank_models_as_empty(cls, value: Any) -> Any:
        # YAML reads a section whose entries are all commented out as null.
        return {} if value is None else value

    @property
    def effective_prices(self) -> dict[str, ModelPrice]:
        """The candidate prices with `prices` on top. A model outside the candidates can get a price this way."""
        candidates = self.calibration.list_candidates() if self.calibration else []
        prices = {
            candidate.model: ModelPrice(candidate.input_price, candidate.output_price) for candidate in candidates
        }
        return prices | self.prices


def load_pipeline_config(config_path: Path | None = None) -> PipelineConfig:
    """Read the selected YAML file and resolve its paths relative to the file.

    Raises:
        ValueError: The file has an unknown section or an invalid value; the message names its location.
    """
    config_path = config_path or app_config.pipeline.config_path
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    pipeline = PipelineConfig.model_validate({} if config is None else config)
    directory = config_path.resolve().parent
    updates = {}
    # An existing PIPELINE_DATA_DIR stays relative to the working directory.
    if "data_dir" in pipeline.app.model_fields_set:
        updates["app"] = pipeline.app.model_copy(update={"data_dir": directory / pipeline.app.data_dir})
    if glossary := pipeline.glossary:
        updates["glossary"] = glossary.model_copy(update={"path": directory / glossary.path})
    if translation := pipeline.translation:
        updates["translation"] = translation.model_copy(update={"source": directory / translation.source})
    if (validation := pipeline.validation) and validation.images_root is not None:
        updates["validation"] = validation.model_copy(update={"images_root": directory / validation.images_root})
    if curation := pipeline.curation:
        updates["curation"] = curation.resolve_paths(directory)
    return pipeline.model_copy(update=updates)
