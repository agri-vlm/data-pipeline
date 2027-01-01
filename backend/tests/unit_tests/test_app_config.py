from pathlib import Path

import pytest

from src.app_config import AppConfig, PipelineConfig, app_config, load_pipeline_config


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


def test_yaml_controls_runtime_and_resolves_data_dir_next_to_config(write_config, monkeypatch):
    path = write_config("app: {title: Pilot, log_level: DEBUG, data_dir: outputs}")
    monkeypatch.setattr(app_config.pipeline, "config_path", path)
    monkeypatch.setattr(app_config.pipeline, "data_dir", Path("old-output"))

    config = load_pipeline_config()

    assert config.app.title == "Pilot"
    assert config.app.log_level == "DEBUG"
    assert config.app.data_dir == path.parent / "outputs"


def test_omitted_runtime_settings_keep_existing_environment_paths(write_config, monkeypatch):
    monkeypatch.setattr(app_config.pipeline, "data_dir", Path("existing"))
    monkeypatch.setattr(app_config.log, "level", "WARNING")

    config = load_pipeline_config(write_config("app: {title: Pilot}"))

    assert config.app.data_dir == Path("existing")
    assert config.app.log_level == "WARNING"


@pytest.mark.parametrize("config_text", ["", "{}", "models:", "models: {}", "model_options:"])
def test_pipeline_config_without_sections_uses_the_defaults(write_config, config_text):
    assert load_pipeline_config(write_config(config_text)) == PipelineConfig()


@pytest.mark.parametrize(
    ("config_text", "location"),
    [
        pytest.param("model: {}", "model\n", id="misspelled_section"),
        pytest.param("app: {log_level: VERBOOSE}", "app.log_level", id="log-level"),
        pytest.param("app: {api_key: example}", "app.api_key", id="no-credentials"),
        pytest.param("question_table: {source_columns: {split: split}}", "question_table.table_columns", id="section"),
        pytest.param("models: {judge: null}", "models.judge", id="role"),
        pytest.param("[models]", "PipelineConfig", id="not_a_mapping"),
        pytest.param("prices: {model: {input_price: .nan, output_price: 1.0}}", "prices", id="nan-price"),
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


AUDIT_SECTION = """
audit:
  confidence: 0.95
  group_1: {ceiling: 0.03, sample_size: 300}
  group_2: {ceiling: 0.05, sample_size: 200}
  double_graded_share: 0.2
  max_samples: 2
"""


def test_default_pipeline_config_loads_the_audit_section():
    audit = load_pipeline_config(Path("configs/default.yaml")).audit

    assert audit is not None
    assert audit.confidence == 0.95
    assert audit.group_1.ceiling == 0.03
    assert audit.group_1.sample_size == 300
    assert audit.group_2.ceiling == 0.05
    assert audit.group_2.sample_size == 200
    assert audit.double_graded_share == 0.2
    assert audit.max_samples == 2


def test_pipeline_config_without_the_audit_section_leaves_it_off(write_config):
    assert load_pipeline_config(write_config("app: {title: Pilot}")).audit is None


def test_audit_section_requires_every_field(write_config):
    without_max_samples = AUDIT_SECTION.replace("  max_samples: 2\n", "")

    with pytest.raises(ValueError) as error:
        load_pipeline_config(write_config(without_max_samples))

    assert "audit.max_samples" in str(error.value)


def test_audit_section_rejects_an_unknown_field(write_config):
    with pytest.raises(ValueError) as error:
        load_pipeline_config(write_config(AUDIT_SECTION + "  unknown_option: 1\n"))

    assert "audit.unknown_option" in str(error.value)


@pytest.mark.parametrize(
    ("old", "new", "location"),
    [
        ("confidence: 0.95", "confidence: 0", "audit.confidence"),
        ("confidence: 0.95", "confidence: 1", "audit.confidence"),
        ("ceiling: 0.03", "ceiling: 0", "audit.group_1.ceiling"),
        ("ceiling: 0.03", "ceiling: 1", "audit.group_1.ceiling"),
        ("ceiling: 0.05", "ceiling: 1", "audit.group_2.ceiling"),
        ("sample_size: 300", "sample_size: 0", "audit.group_1.sample_size"),
        ("sample_size: 200", "sample_size: 0", "audit.group_2.sample_size"),
        ("double_graded_share: 0.2", "double_graded_share: -0.1", "audit.double_graded_share"),
        ("double_graded_share: 0.2", "double_graded_share: 1.1", "audit.double_graded_share"),
        ("max_samples: 2", "max_samples: 0", "audit.max_samples"),
    ],
)
def test_audit_section_rejects_out_of_range_values(write_config, old, new, location):
    with pytest.raises(ValueError) as error:
        load_pipeline_config(write_config(AUDIT_SECTION.replace(old, new)))

    assert location in str(error.value)
