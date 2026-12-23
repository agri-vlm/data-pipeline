"""Application settings: one root settings object read from the environment and `.env`."""

from pathlib import Path

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class LogSettings(BaseModel):
    level: str = "INFO"


class PipelineSettings(BaseModel):
    config_path: Path = Path("configs/default.yaml")
    data_dir: Path = Path("data")


class AppConfig(BaseSettings):
    app_title: str = "data-pipeline"
    log: LogSettings = Field(default_factory=LogSettings)
    pipeline: PipelineSettings = Field(default_factory=PipelineSettings)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_nested_delimiter="_",
        env_nested_max_split=1,
        extra="ignore",
    )


app_config = AppConfig()
