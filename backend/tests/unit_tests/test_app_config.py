from pathlib import Path

import pytest

from src.app_config import AppConfig, PipelineConfig, load_pipeline_config


def test_nested_env_overrides_settings(monkeypatch):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("PIPELINE_CONFIG_PATH", "configs/other.yaml")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    configuration = AppConfig(_env_file=None)

    assert configuration.log.level == "DEBUG"
    assert configuration.pipeline.config_path == Path("configs/other.yaml")
    assert configuration.openai.api_key.get_secret_value() == "test-key"
    assert "test-key" not in repr(configuration)


@pytest.fixture
def write_config(tmp_path):
    def write(text: str) -> Path:
        config_path = tmp_path / "pipeline.yaml"
        config_path.write_text(text, encoding="utf-8")
        return config_path

    return write


def test_pipeline_config_gives_typed_sections(write_config):
    config = load_pipeline_config(
        write_config("models: {translation: {model: demo:model-a, settings: {thinking: low}}}")
    )

    assert config.models["translation"].model == "demo:model-a"
    assert config.models["translation"].settings == {"thinking": "low"}
    assert config.question_table is None


@pytest.mark.parametrize("config_text", ["", "{}", "models:", "models: {}"])
def test_pipeline_config_without_sections_uses_the_defaults(write_config, config_text):
    assert load_pipeline_config(write_config(config_text)) == PipelineConfig()


@pytest.mark.parametrize(
    ("config_text", "location"),
    [
        pytest.param("model: {}", "model\n", id="misspelled_section"),
        pytest.param("question_table: {source_columns: {split: split}}", "question_table.table_columns", id="section"),
        pytest.param("models: {judge: null}", "models.judge", id="role"),
        pytest.param("[models]", "PipelineConfig", id="not_a_mapping"),
    ],
)
def test_invalid_pipeline_config_names_the_location(write_config, config_text, location):
    with pytest.raises(ValueError) as error:
        load_pipeline_config(write_config(config_text))

    assert location in str(error.value)


def test_pipeline_config_resolves_validation_images_root(write_config):
    config_path = write_config(
        """
validation:
  policy_version: val-1
  judge_roles: [judge_a, judge_b]
  judge_prompt: Judge.
  images_root: ../images
"""
    )
    config = load_pipeline_config(config_path)

    assert config.validation is not None
    assert config.validation.policy_version == "val-1"
    assert config.validation.images_root == config_path.resolve().parent / "../images"


def test_pipeline_config_reads_the_commented_calibration_example(write_config):
    lines = Path("configs/default.yaml").read_text(encoding="utf-8").splitlines()
    example = lines[lines.index("# calibration:") :]

    config = load_pipeline_config(write_config("\n".join(line.removeprefix("# ") for line in example)))

    assert config.calibration is not None
    assert config.calibration.list_combinations()


def test_default_pipeline_config_leaves_calibration_off():
    assert load_pipeline_config(Path("configs/default.yaml")).calibration is None
