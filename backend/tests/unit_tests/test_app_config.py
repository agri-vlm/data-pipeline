from pathlib import Path

from src.app_config import AppConfig


def test_nested_env_overrides_settings(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("PIPELINE_CONFIG_PATH", "configs/other.yaml")

    configuration = AppConfig(_env_file=None)

    assert configuration.log.level == "DEBUG"
    assert configuration.pipeline.config_path == Path("configs/other.yaml")
