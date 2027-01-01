"""Integration tests for prompt versioning, separated metrics and live production activation (Issue #41).

Pins the HTTP contract — route shapes, status codes and payload fields — for `src/prompts/`
and the console screens.

Pinned response shapes:
- `GET /api/v1/prompts` -> `{translation: {active_version, versions}, validation: {...},
  production: {active, policy_version, calibration_run_id, ineligible_reason},
  locked_policies: [{calibration_run_id, policy_version, eligible, ineligible_reason,
  final_metrics, translation_version, validation_version}]}`.
- A version summary is `{version, sha256, note, origins, is_active, is_yaml, is_production}`.
- `GET /api/v1/prompts/{kind}/{version}` adds `content` and the four separated metric lists
  `translation_refine_metrics`, `translation_evaluation_metrics`, `validation_refine_metrics`,
  `validation_evaluation_metrics`.
- `GET /api/v1/prompts/{kind}/diff` -> `{lines: [{op: "equal"|"add"|"remove", text}], added, removed}`.
- `GET /api/v1/prompts/runs/{run_id}` -> exactly `{translation: {version, sha256},
  validation: {version, sha256}}`.
"""

import asyncio
import hashlib
import json
import threading
import time
from types import SimpleNamespace

import duckdb
import pytest
import yaml
from fastapi.testclient import TestClient
from openai.resources import AsyncModels
from openai.types import Model
from pydantic import SecretStr
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from test_calibration import Workspace, World

from src.app_config import app_config, load_pipeline_config
from src.main import app
from src.prompts.resolve import resolve_active_config
from src.prompts.store import PromptStore
from src.runs.policy import hash_json

PROMPTS_URL = "/api/v1/prompts"
PIPELINE_CONFIG_URL = "/api/v1/pipeline/config"
SETTINGS_URL = "/api/v1/settings/models"
RUNS_URL = "/api/v1/runs"


def prompt_sha256(content: str) -> str:
    """The registry identity of a prompt: the SHA-256 of its stripped content."""
    return hashlib.sha256(content.strip().encode("utf-8")).hexdigest()


def overview(client: TestClient) -> dict:
    response = client.get(PROMPTS_URL)
    assert response.status_code == 200, response.text
    return response.json()


def version_summaries(body: dict, kind: str) -> list[dict]:
    return body[kind]["versions"]


def pipeline_status(client: TestClient) -> dict:
    response = client.get(PIPELINE_CONFIG_URL)
    assert response.status_code == 200, response.text
    return response.json()


async def _retrieve_model(self, model, **kwargs):
    """Accept every model, so a settings save never reaches the network."""
    return Model(id=model, object="model", created=0, owned_by="openai")


def start_run(client: TestClient, env, run_id: str, *, mode: str = "dry_run", pairs: int = 2) -> dict:
    """Import the pair file, select pairs and start one API run."""
    imported = client.post(
        "/api/v1/datasets/import",
        content=env.parquet.read_bytes(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert imported.status_code == 200, imported.text
    selection = client.post(
        "/api/v1/selections",
        json={"dataset_id": imported.json()["dataset_id"], "sample_size": pairs, "seed": 1, "method": "random"},
    )
    assert selection.status_code == 200, selection.text
    started = client.post(
        RUNS_URL,
        json={
            "run_id": run_id,
            "selection_id": selection.json()["selection_id"],
            "mode": mode,
            "processing_size": 1,
            "auto_repair": False,
        },
    )
    assert started.status_code == 200, started.text
    return started.json()


def wait_run(client: TestClient, run_id: str) -> dict:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        summary = client.get(f"{RUNS_URL}/{run_id}").json()
        if summary["status"] != "running":
            return summary
        time.sleep(0.01)
    pytest.fail(f"Run {run_id} did not finish")


def read_run_policy(env, run_id: str, stage: str, mode: str = "dry_run") -> dict:
    path = env.root / "api-runs" / mode / run_id / f"{stage}-policy.json"
    return json.loads(path.read_text(encoding="utf-8"))


def complete_step(client: TestClient, run_id: str, step: str) -> dict:
    """Run one calibration step through the console API, grading the blind sheet when it stops."""
    url = f"/api/v1/calibration/{run_id}"
    response = client.post(f"{url}/{step}", json={})
    assert response.status_code == 200, response.text
    run = response.json()
    if run["status"] == "waiting_for_grades":
        sheet = run["sheet"]
        grades = [
            {"item_id": row["item_id"], "has_error": "sai" in row["answer_vietnamese"], "note": ""}
            for row in sheet["items"]
        ]
        saved = client.put(f"{url}/grades", json={"revision": sheet["revision"], "grades": grades})
        assert saved.status_code == 200, saved.text
        response = client.post(f"{url}/{step}", json={})
        assert response.status_code == 200, response.text
        run = response.json()
    return run


def calibrate_to_locked(client: TestClient, run_id: str = "pilot") -> dict:
    """Drive refine -> grid -> final to a locked config with the default fake world."""
    for step in ("refine", "grid", "final"):
        run = complete_step(client, run_id, step)
    assert run["status"] == "locked", run
    return run


class ApiEnv:
    """A pipeline YAML with translation and validation roles, fake models and no network."""

    def __init__(self, root, monkeypatch) -> None:
        self.root = root
        self.parquet = root / "pairs.parquet"
        self.config_path = root / "pipeline.yaml"
        (root / "names.csv").write_text("source,target\ntea,chè\n", encoding="utf-8")
        with duckdb.connect() as connection:
            connection.execute(
                "CREATE TABLE pairs (qa_id VARCHAR, image_id VARCHAR, split_group_id VARCHAR, split VARCHAR,"
                " question_category VARCHAR, question VARCHAR, answer VARCHAR, crop VARCHAR, disease VARCHAR,"
                " category VARCHAR, severity VARCHAR)"
            )
            connection.executemany(
                "INSERT INTO pairs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        f"p{n}",
                        f"img{n}",
                        f"grp{n}",
                        "val",
                        "diagnosis",
                        f"What is sample {n}?",
                        f"Disease {n}",
                        "tea",
                        "rust",
                        "disease",
                        "mild",
                    )
                    for n in range(1, 5)
                ],
            )
            connection.execute(f"COPY pairs TO '{self.parquet}' (FORMAT parquet)")
        self.write_config()
        monkeypatch.setattr(app_config.pipeline, "config_path", self.config_path)
        monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
        self.gate = SimpleNamespace(pause=False, entered=threading.Event(), release=threading.Event())
        monkeypatch.setattr("src.pipeline.runtime.build_models", self._build_models)
        monkeypatch.setattr(AsyncModels, "retrieve", _retrieve_model)

    def write_config(self, prompt: str = "Translate.") -> None:
        config = {
            "app": {"data_dir": str(self.root)},
            "providers": {"openai": {"base_url": None, "settings": {"openai_store": False}}},
            "models": {
                "translation": {"model": "openai:translator-1", "settings": {"thinking": "low"}},
                "judge_a": {"model": "openai:judge-1", "settings": {"thinking": "low"}},
            },
            "model_options": {
                "translator-1": {"model": "openai:translator-1", "settings": {"thinking": "low"}},
                "translator-2": {"model": "openai:translator-2", "settings": {"thinking": "low"}},
                "judge-1": {"model": "openai:judge-1", "settings": {"thinking": "low"}},
            },
            "glossary": {"path": str(self.root / "names.csv"), "version": "v1"},
            "translation": {
                "source": str(self.parquet),
                "policy_version": "draft",
                "prompt": prompt,
            },
            "translation_rules": {"english_words": ["leaf"]},
            "validation": {"judge_roles": ["judge_a"], "policy_version": "draft", "judge_prompt": "Judge."},
        }
        self.config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    def edit_config(self, change) -> None:
        config = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        change(config)
        self.config_path.write_text(yaml.safe_dump(config), encoding="utf-8")

    def _build_models(self, providers, roles, clients):
        return {name: FunctionModel(self._answer, model_name=role.model) for name, role in roles.items()}

    async def _answer(self, messages: list, info: AgentInfo) -> ModelResponse:
        if self.gate.pause:
            self.gate.entered.set()
            await asyncio.to_thread(self.gate.release.wait, 5)
        payload = json.loads(messages[-1].parts[-1].content)
        if "question_vietnamese" in payload:
            output = {"vote": "pass", "reason": "Correct", "correction": None}
        else:
            number = payload["answer_english"].split()[-1]
            output = {"question_vietnamese": f"Câu hỏi {number}?", "answer_vietnamese": f"Bệnh {number}"}
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, output)],
            usage=RequestUsage(input_tokens=100, output_tokens=10),
        )


class GatedWorld(World):
    """A World whose model calls can pause, so a test can act while a run is active."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = SimpleNamespace(pause=False, entered=threading.Event(), release=threading.Event())

    def _answer_as(self, name: str):
        answer = super()._answer_as(name)

        async def gated(messages: list, info: AgentInfo) -> ModelResponse:
            if self.gate.pause:
                self.gate.entered.set()
                await asyncio.to_thread(self.gate.release.wait, 5)
            return await answer(messages, info)

        return gated


class CalEnv:
    """A calibration workspace driven through the HTTP API with fake models and no network.

    The source YAML has no `app` section, so `locked.yaml` carries no `app.data_dir` (B1).
    """

    def __init__(self, root, monkeypatch) -> None:
        self.root = root
        self.workspace = Workspace(root)
        self.world = GatedWorld()
        self.gate = self.world.gate
        self.parquet = root / "curated.parquet"
        config = self.workspace.config.model_dump(mode="json", exclude_none=True, exclude={"app"})
        # Roles for API runs, aligned with the roles a locked config writes.
        config["models"] = {
            "translation": {"model": "openai:sage"},
            "judge_a": {"model": "openai:beta"},
            "judge_b": {"model": "openai:gamma"},
            "judge_c": {"model": "openai:delta"},
        }
        config["model_options"] = {
            "sage": {"model": "openai:sage"},
            "omega": {"model": "openai:omega"},
            "beta": {"model": "openai:beta"},
            "gamma": {"model": "openai:gamma"},
            "delta": {"model": "openai:delta"},
        }
        config["validation"]["judge_roles"] = ["judge_a", "judge_b", "judge_c"]
        self.config_path = root / "pilot.yaml"
        self.config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
        monkeypatch.setattr(app_config.pipeline, "config_path", self.config_path)
        monkeypatch.setattr(app_config.pipeline, "data_dir", root)
        monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
        monkeypatch.setattr("src.pipeline.runtime.build_models", self._build_models)
        monkeypatch.setattr(AsyncModels, "retrieve", _retrieve_model)

    def _build_models(self, providers, roles, clients):
        models = self.world.build_models(self.workspace.config)
        return {name: models[role.model.split(":")[1]] for name, role in roles.items()}


@pytest.fixture
def api_env(tmp_path, monkeypatch) -> ApiEnv:
    return ApiEnv(tmp_path, monkeypatch)


@pytest.fixture
def cal_env(tmp_path, monkeypatch) -> CalEnv:
    return CalEnv(tmp_path, monkeypatch)


def candidate(name: str) -> dict:
    return {"name": name, "model": f"openai:{name}", "input_price": 1.0, "output_price": 1.0}


CALIBRATION = {
    "translators": [candidate("alpha")],
    "judges": [candidate("beta"), candidate("gamma"), candidate("delta")],
    "held_out_share": 0.25,
    "fold_count": 3,
    "seed": 1,
    "bootstrap_resamples": 200,
    "min_pass_votes_options": [2, 3],
    "baseline": {"translator": candidate("luna"), "judges": [candidate("luna")] * 3},
    "refinement_models": {
        "translator": candidate("alpha"),
        "judges": [candidate("beta"), candidate("gamma"), candidate("delta")],
    },
    "refinement_sample_size": 6,
    "thresholds": {
        "agreement_floor": 0.8,
        "recall_floor": 0.4,
        "missed_error_ceiling": 0.3,
        "human_share_ceiling": 0.2,
        "recall_margin": 0.1,
        "missed_error_margin": 0.1,
        "refinement_error_ceiling": 0.1,
    },
}


@pytest.fixture
def locked_env(api_env, monkeypatch) -> ApiEnv:
    """An ApiEnv whose startup config is a verified locked.yaml, so production is active from the YAML."""
    run_directory = api_env.root / "calibration" / "pilot"
    run_directory.mkdir(parents=True)
    config = yaml.safe_load(api_env.config_path.read_text(encoding="utf-8"))
    config["translation"]["policy_version"] = "locked"
    config["validation"]["policy_version"] = "locked"
    config["calibration"] = CALIBRATION
    config_path = run_directory / "locked.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    state = {
        "pins": {"glossary": hash_json(["v1", [("tea", "chè")]])},
        "final": {"failures": [], "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest()},
    }
    (run_directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", config_path)
    return api_env


def test_yaml_prompts_are_discovered_as_version_one(api_env):
    with TestClient(app) as client:
        body = overview(client)

    assert body["production"]["active"] is False
    assert body["locked_policies"] == []
    for kind, content in (("translation", "Translate."), ("validation", "Judge.")):
        family = body[kind]
        assert family["active_version"] == 1
        assert [v["version"] for v in family["versions"]] == [1]
        v1 = family["versions"][0]
        assert v1["sha256"] == prompt_sha256(content)
        assert v1["is_active"] is True
        assert v1["is_yaml"] is True
        assert v1["is_production"] is False


def test_run_policies_are_discovered_in_order(api_env):
    with TestClient(app) as client:
        start_run(client, api_env, "run1")
        assert wait_run(client, "run1")["status"] == "completed"
        start_run(client, api_env, "run2")
        assert wait_run(client, "run2")["status"] == "completed"

    # A changed prompt with the same policy_version starts a new version after a restart.
    api_env.edit_config(lambda config: config["translation"].update({"prompt": "Translate better."}))
    with TestClient(app) as client:
        start_run(client, api_env, "run3")
        assert wait_run(client, "run3")["status"] == "completed"
        body = overview(client)
        for run_id, expected in (("run1", 1), ("run2", 1), ("run3", 2)):
            links = client.get(f"{PROMPTS_URL}/runs/{run_id}")
            assert links.status_code == 200, links.text
            assert links.json()["translation"]["version"] == expected
        detail = client.get(f"{PROMPTS_URL}/translation/1").json()
        assert [run["run_id"] for run in detail["runs"]] == ["run2", "run1"]

    translations = version_summaries(body, "translation")
    assert [v["version"] for v in translations] == [1, 2]
    first, second = translations
    assert first["sha256"] == prompt_sha256("Translate.")
    assert first["is_yaml"] is False
    assert "run" in first["origins"]
    assert second["sha256"] == prompt_sha256("Translate better.")
    assert second["is_yaml"] is True
    # Identical content across runs maps to the same version.
    assert [v["version"] for v in version_summaries(body, "validation")] == [1]


def test_rebuilt_registry_numbers_prompts_by_source_order(api_env):
    with TestClient(app) as client:
        start_run(client, api_env, "run1")
        assert wait_run(client, "run1")["status"] == "completed"

    calibration = api_env.root / "calibration"
    for name, content in (
        ("b", json.dumps({"grid_translation_prompt": "From b."})),
        ("a", json.dumps({"grid_translation_prompt": "From a."})),
        ("corrupt", "{corrupt"),
    ):
        (calibration / name).mkdir(parents=True)
        (calibration / name / "state.json").write_text(content, encoding="utf-8")
    locked = yaml.safe_load(api_env.config_path.read_text(encoding="utf-8"))
    locked["translation"]["prompt"] = "Locked."
    (calibration / "a" / "locked.yaml").write_text(yaml.safe_dump(locked), encoding="utf-8")
    api_env.edit_config(lambda config: config["translation"].update({"prompt": "From YAML."}))
    (api_env.root / "prompts" / "registry.json").unlink()

    with TestClient(app) as client:
        versions = version_summaries(overview(client), "translation")
    assert [(version["version"], version["sha256"], version["origins"]) for version in versions] == [
        (1, prompt_sha256("Translate."), ["run"]),
        (2, prompt_sha256("From a."), ["calibration"]),
        (3, prompt_sha256("From b."), ["calibration"]),
        (4, prompt_sha256("Locked."), ["locked"]),
        (5, prompt_sha256("From YAML."), ["yaml"]),
    ]


def test_create_version_strips_whitespace_and_stores_the_note(api_env):
    with TestClient(app) as client:
        response = client.post(
            f"{PROMPTS_URL}/translation",
            json={"content": "  Translate well. \n", "note": "  Clearer wording  "},
        )
        assert response.status_code == 201, response.text
        created = response.json()
        assert created["version"] == 2
        assert created["sha256"] == prompt_sha256("Translate well.")
        assert created["note"] == "Clearer wording"
        assert created["is_active"] is False

        detail = client.get(f"{PROMPTS_URL}/translation/2")
        assert detail.status_code == 200, detail.text
        assert detail.json()["content"] == "Translate well."

        body = overview(client)
        assert [v["version"] for v in version_summaries(body, "translation")] == [1, 2]
        assert body["translation"]["active_version"] == 1
        assert version_summaries(body, "translation")[0]["is_yaml"] is True


def test_create_duplicate_returns_409_naming_the_existing_version(api_env):
    with TestClient(app) as client:
        created = client.post(f"{PROMPTS_URL}/translation", json={"content": "Translate well."})
        assert created.status_code == 201, created.text

        duplicate_yaml = client.post(f"{PROMPTS_URL}/translation", json={"content": " Translate. "})
        assert duplicate_yaml.status_code == 409
        assert "v1" in duplicate_yaml.json()["detail"]

        duplicate_console = client.post(f"{PROMPTS_URL}/translation", json={"content": "Translate well."})
        assert duplicate_console.status_code == 409
        assert "v2" in duplicate_console.json()["detail"]

        # Nothing was registered by the refused requests.
        body = overview(client)
        assert [v["version"] for v in version_summaries(body, "translation")] == [1, 2]


def test_create_refuses_a_non_json_content_type(api_env):
    with TestClient(app) as client:
        response = client.post(
            f"{PROMPTS_URL}/translation",
            content=json.dumps({"content": "Translate well."}),
            headers={"Origin": "https://example.org", "Content-Type": "text/plain"},
        )

    assert response.status_code == 415, response.text


def test_create_refuses_an_unknown_kind_and_blank_content(api_env):
    with TestClient(app) as client:
        unknown = client.post(f"{PROMPTS_URL}/ghost", json={"content": "Translate well."})
        assert unknown.status_code == 422
        blank = client.post(f"{PROMPTS_URL}/translation", json={"content": "   "})
        assert blank.status_code == 422


def test_diff_between_versions(api_env):
    with TestClient(app) as client:
        created = client.post(
            f"{PROMPTS_URL}/translation",
            json={"content": "Translate.\nKeep the glossary terms."},
        )
        assert created.status_code == 201, created.text

        forward = client.get(f"{PROMPTS_URL}/translation/diff", params={"from_version": 1, "to_version": 2})
        assert forward.status_code == 200, forward.text
        diff = forward.json()
        assert [(line["op"], line["text"]) for line in diff["lines"]] == [
            ("equal", "Translate."),
            ("add", "Keep the glossary terms."),
        ]
        assert diff["added"] == 1
        assert diff["removed"] == 0

        backward = client.get(f"{PROMPTS_URL}/translation/diff", params={"from_version": 2, "to_version": 1})
        assert backward.status_code == 200, backward.text
        diff = backward.json()
        assert [(line["op"], line["text"]) for line in diff["lines"]] == [
            ("equal", "Translate."),
            ("remove", "Keep the glossary terms."),
        ]
        assert diff["added"] == 0
        assert diff["removed"] == 1

        unknown = client.get(f"{PROMPTS_URL}/translation/diff", params={"from_version": 1, "to_version": 99})
        assert unknown.status_code == 404


def test_activate_switches_the_prompt_live_and_survives_a_restart(api_env):
    with TestClient(app) as client:
        created = client.post(f"{PROMPTS_URL}/translation", json={"content": "Translate well."})
        assert created.status_code == 201, created.text

        activated = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 2})
        assert activated.status_code == 200, activated.text
        body = activated.json()
        assert body["translation"]["active_version"] == 2
        assert body["validation"]["active_version"] == 1

        # The new prompt applies without a restart.
        start_run(client, api_env, "live-run")
        assert wait_run(client, "live-run")["status"] == "completed"
        assert read_run_policy(api_env, "live-run", "translation")["prompt"] == "Translate well."
        assert read_run_policy(api_env, "live-run", "validation")["judge_prompt"] == "Judge."

    with TestClient(app) as client:
        body = overview(client)
        assert body["translation"]["active_version"] == 2
        start_run(client, api_env, "live-run-2")
        assert wait_run(client, "live-run-2")["status"] == "completed"
        assert read_run_policy(api_env, "live-run-2", "translation")["prompt"] == "Translate well."


def test_activating_one_family_preserves_the_other(api_env):
    with TestClient(app) as client:
        for kind, content in (("translation", "Translate well."), ("validation", "Judge carefully.")):
            created = client.post(f"{PROMPTS_URL}/{kind}", json={"content": content})
            assert created.status_code == 201, created.text

        activated = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 2})
        assert activated.status_code == 200, activated.text
        assert activated.json()["translation"]["active_version"] == 2
        assert activated.json()["validation"]["active_version"] == 1

        activated = client.put(f"{PROMPTS_URL}/active", json={"validation_version": 2})
        assert activated.status_code == 200, activated.text
        body = activated.json()
        assert body["translation"]["active_version"] == 2
        assert body["validation"]["active_version"] == 2


def test_activate_requires_one_version_and_knows_its_versions(api_env):
    with TestClient(app) as client:
        empty = client.put(f"{PROMPTS_URL}/active", json={})
        assert empty.status_code == 422
        nulls = client.put(f"{PROMPTS_URL}/active", json={"translation_version": None, "validation_version": None})
        assert nulls.status_code == 422
        unknown = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 99})
        assert unknown.status_code == 404


def test_switching_or_creating_prompts_away_from_production_turns_production_off(locked_env):
    with TestClient(app) as client:
        assert pipeline_status(client)["capabilities"]["production"] is True

        # Create & activate immediately switches prompt and turns startup production off.
        created = client.post(
            f"{PROMPTS_URL}/translation",
            json={"content": "Brand new prompt.", "activate": True},
        )
        assert created.status_code == 201, created.text
        assert created.json()["version"] == 2
        body = overview(client)
        assert body["translation"]["active_version"] == 2
        assert pipeline_status(client)["capabilities"]["production"] is False
        assert pipeline_status(client)["active_policy_version"] is None

        # Switching back to the startup locked YAML prompt (v1) restores startup production.
        back = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 1})
        assert back.status_code == 200, back.text
        assert back.json()["production"]["active"] is True
        assert pipeline_status(client)["capabilities"]["production"] is True

        # PUT /active to v2 turns production off without a confirmation step.
        switched = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 2})
        assert switched.status_code == 200, switched.text
        assert switched.json()["translation"]["active_version"] == 2
        assert pipeline_status(client)["capabilities"]["production"] is False


def test_deactivate_refuses_a_startup_locked_yaml(locked_env):
    with TestClient(app) as client:
        response = client.post(f"{PROMPTS_URL}/production/deactivate", json={})

        assert response.status_code == 409
        assert pipeline_status(client)["capabilities"]["production"] is True


def test_run_prompt_links_are_exact(api_env):
    with TestClient(app) as client:
        start_run(client, api_env, "linked-run")
        assert wait_run(client, "linked-run")["status"] == "completed"

        links = client.get(f"{PROMPTS_URL}/runs/linked-run")
        assert links.status_code == 200, links.text
        assert links.json() == {
            "translation": {"version": 1, "sha256": prompt_sha256("Translate.")},
            "validation": {"version": 1, "sha256": prompt_sha256("Judge.")},
        }
        assert client.get(f"{PROMPTS_URL}/runs/unknown-run").status_code == 404

        # A run started under an override links to the overridden version.
        created = client.post(f"{PROMPTS_URL}/translation", json={"content": "Translate well."})
        assert created.status_code == 201, created.text
        activated = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 2})
        assert activated.status_code == 200, activated.text
        start_run(client, api_env, "linked-run-2")
        assert wait_run(client, "linked-run-2")["status"] == "completed"
        links = client.get(f"{PROMPTS_URL}/runs/linked-run-2")
        assert links.status_code == 200, links.text
        assert links.json()["translation"] == {"version": 2, "sha256": prompt_sha256("Translate well.")}
        assert links.json()["validation"] == {"version": 1, "sha256": prompt_sha256("Judge.")}


def test_calibration_prompt_versioning_workflow_without_restart(cal_env):
    with TestClient(app) as client:
        body = overview(client)
        assert [v["version"] for v in version_summaries(body, "translation")] == [1]
        assert version_summaries(body, "translation")[0]["sha256"] == prompt_sha256("Translate.")
        assert [v["version"] for v in version_summaries(body, "validation")] == [1]
        assert version_summaries(body, "validation")[0]["sha256"] == prompt_sha256("Judge.")

        # Round 1 refines the YAML prompts v1.
        run = complete_step(client, "pilot", "refine")
        assert run["step"] == "grid"

        # A new translation prompt is created and activated live, without a restart.
        created = client.post(
            f"{PROMPTS_URL}/translation",
            json={"content": "Translate well.", "note": "Round 2 wording", "activate": True},
        )
        assert created.status_code == 201, created.text
        assert created.json()["version"] == 2
        body = overview(client)
        assert body["translation"]["active_version"] == 2

        # Round 2 starts on a new sample with the new prompt, still without a restart.
        run = complete_step(client, "pilot", "refine")
        assert run["step"] == "grid"
        state = json.loads((cal_env.root / "calibration" / "pilot" / "state.json").read_text(encoding="utf-8"))
        assert len(state["rounds"]) == 2
        assert not set(state["rounds"][0]["pair_ids"]) & set(state["rounds"][1]["pair_ids"])

        run = complete_step(client, "pilot", "grid")
        assert run["step"] == "final"
        run = complete_step(client, "pilot", "final")
        assert run["status"] == "locked"
        assert run["policy_version"].startswith("cal-pilot-")

        # B1: the source YAML has no app.data_dir, so locked.yaml carries none.
        locked_path = cal_env.root / "calibration" / "pilot" / "locked.yaml"
        locked = yaml.safe_load(locked_path.read_text(encoding="utf-8"))
        assert "app" not in locked
        assert locked["translation"]["prompt"] == "Translate well."

        # Separated metrics: the translation detail carries only translation metrics.
        detail_response = client.get(f"{PROMPTS_URL}/translation/2")
        assert detail_response.status_code == 200, detail_response.text
        detail = detail_response.json()
        assert detail["content"] == "Translate well."
        assert detail["validation_refine_metrics"] == []
        assert detail["validation_evaluation_metrics"] == []
        refine = detail["translation_refine_metrics"]
        assert len(refine) == 1
        assert refine[0]["error_rate"] == {"numerator": 0, "denominator": 6, "value": 0.0}
        assert "sage" in refine[0]["translator_model"]
        assert refine[0]["paired_validation_version"] == 1
        evaluation = detail["translation_evaluation_metrics"]
        assert evaluation
        for metric in evaluation:
            assert metric["paired_validation_version"] == 1
            assert set(metric) >= {"translation_errors", "repair_success", "cost_per_pair"}
            assert set(metric["translation_errors"]) == {"numerator", "denominator", "value"}

        # The validation detail carries only validation metrics, paired across both rounds.
        detail_response = client.get(f"{PROMPTS_URL}/validation/1")
        assert detail_response.status_code == 200, detail_response.text
        detail = detail_response.json()
        assert detail["translation_refine_metrics"] == []
        assert detail["translation_evaluation_metrics"] == []
        refine = detail["validation_refine_metrics"]
        assert len(refine) == 2
        assert sorted(metric["paired_translation_version"] for metric in refine) == [1, 2]
        for metric in refine:
            assert metric["kappa"] is not None
            assert metric["raw_agreement"] is not None
            assert set(metric["planted_caught"]) == {"numerator", "denominator", "value"}
            assert metric["judge_models"]
        evaluation = detail["validation_evaluation_metrics"]
        assert evaluation
        assert {"grid", "final"} <= {metric["phase"] for metric in evaluation}
        for metric in evaluation:
            assert metric["paired_translation_version"] == 2
            assert set(metric) >= {"recall", "recall_bound", "precision", "missed_errors", "judges", "planted"}
            if metric["phase"] == "grid":
                assert metric["judges"] and metric["planted"]


def test_a_legacy_round_recovers_its_prompts_from_the_policy_files(cal_env):
    with TestClient(app) as client:
        run = complete_step(client, "pilot", "refine")
        assert run["step"] == "grid"
        created = client.post(
            f"{PROMPTS_URL}/translation",
            json={"content": "Translate well.", "activate": True},
        )
        assert created.status_code == 201, created.text
        run = complete_step(client, "pilot", "refine")
        assert run["step"] == "grid"

        # A state.json written before prompt recording: the rounds carry no prompt fields.
        state_path = cal_env.root / "calibration" / "pilot" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        for round_ in state["rounds"]:
            for key in (
                "translation_prompt",
                "validation_prompt",
                "translation_prompt_sha256",
                "validation_prompt_sha256",
                "models",
            ):
                round_.pop(key, None)
        state_path.write_text(json.dumps(state), encoding="utf-8")

        # Discovery recovers the prompts from runs/refine/roundN/*-policy.json without crashing.
        body = overview(client)
        assert [v["version"] for v in version_summaries(body, "translation")] == [1, 2]
        detail = client.get(f"{PROMPTS_URL}/translation/2")
        assert detail.status_code == 200, detail.text
        assert detail.json()["content"] == "Translate well."
        assert len(detail.json()["translation_refine_metrics"]) == 1
        detail = client.get(f"{PROMPTS_URL}/validation/1")
        assert detail.status_code == 200, detail.text
        assert len(detail.json()["validation_refine_metrics"]) == 2


def test_live_production_activation_and_restart(cal_env):
    with TestClient(app) as client:
        calibrate_to_locked(client, "pilot")
        locked_path = cal_env.root / "calibration" / "pilot" / "locked.yaml"
        assert "app" not in yaml.safe_load(locked_path.read_text(encoding="utf-8"))

        body = overview(client)
        entry = next(e for e in body["locked_policies"] if e["calibration_run_id"] == "pilot")
        assert entry["eligible"] is True
        assert entry["final_metrics"]
        assert entry["translation_version"] == 1
        assert entry["validation_version"] == 1
        policy_version = entry["policy_version"]
        assert policy_version.startswith("cal-pilot-")

        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text
        body = activated.json()
        assert body["production"]["active"] is True
        assert body["production"]["policy_version"] == policy_version
        assert body["production"]["calibration_run_id"] == "pilot"
        status = pipeline_status(client)
        assert status["capabilities"]["production"] is True
        assert status["active_policy_version"] == policy_version
        for kind in ("translation", "validation"):
            versions = {v["version"]: v for v in version_summaries(body, kind)}
            assert versions[1]["is_production"] is True

        # A production run starts on the live runtime.
        start_run(client, cal_env, "prod-run", mode="production")
        assert wait_run(client, "prod-run")["status"] == "completed"

    with TestClient(app) as client:
        status = pipeline_status(client)
        assert status["capabilities"]["production"] is True
        assert status["active_policy_version"] == policy_version
        assert overview(client)["production"]["active"] is True


def test_deactivate_turns_production_off_without_resurrecting_overrides(cal_env):
    with TestClient(app) as client:
        # A trial-mode override exists before the calibration run.
        created = client.post(f"{PROMPTS_URL}/translation", json={"content": "Translate well."})
        assert created.status_code == 201, created.text
        activated = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 2})
        assert activated.status_code == 200, activated.text
        assert overview(client)["translation"]["active_version"] == 2

        calibrate_to_locked(client, "pilot")
        body = overview(client)
        entry = next(e for e in body["locked_policies"] if e["calibration_run_id"] == "pilot")
        assert entry["translation_version"] == 2

        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text

        deactivated = client.post(f"{PROMPTS_URL}/production/deactivate", json={})
        assert deactivated.status_code == 200, deactivated.text
        body = deactivated.json()
        assert body["production"]["active"] is False
        # The old trial override does not come back: the YAML prompt v1 is active again.
        assert body["translation"]["active_version"] == 1
        assert pipeline_status(client)["capabilities"]["production"] is False

    with TestClient(app) as client:
        body = overview(client)
        assert body["production"]["active"] is False
        assert body["translation"]["active_version"] == 1


@pytest.mark.parametrize("tamper", ["locked_yaml", "glossary"], ids=["locked-yaml", "glossary"])
def test_a_tampered_lock_is_refused_and_falls_back_on_restart(cal_env, tamper):
    with TestClient(app) as client:
        calibrate_to_locked(client, "pilot")
        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text

        if tamper == "locked_yaml":
            locked_path = cal_env.root / "calibration" / "pilot" / "locked.yaml"
            locked_path.write_text(locked_path.read_text(encoding="utf-8") + "\n# changed after locking\n")
        else:
            (cal_env.root / "glossary.csv").write_text("source,target\ntea,trà\n", encoding="utf-8")

        refused = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert refused.status_code == 409

    # The restart never crashes: production falls back to off with a reason.
    with TestClient(app) as client:
        status = pipeline_status(client)
        assert status["capabilities"]["production"] is False
        assert status["active_policy_version"] is None
        body = overview(client)
        assert body["production"]["active"] is False
        assert body["production"]["ineligible_reason"]
        entry = next(e for e in body["locked_policies"] if e["calibration_run_id"] == "pilot")
        assert entry["eligible"] is False
        assert entry["ineligible_reason"]


def test_a_repeated_model_smoke_test_lock_is_ineligible(cal_env):
    with TestClient(app) as client:
        calibrate_to_locked(client, "pilot")
        pilot = cal_env.root / "calibration" / "pilot"
        smoke = cal_env.root / "calibration" / "smoke"
        smoke.mkdir()
        locked = yaml.safe_load((pilot / "locked.yaml").read_text(encoding="utf-8"))
        # A smoke test that seats one model in two production roles never verifies as a policy.
        locked["models"]["translation"]["model"] = locked["models"]["judge_a"]["model"]
        (smoke / "locked.yaml").write_text(yaml.safe_dump(locked), encoding="utf-8")
        state = json.loads((pilot / "state.json").read_text(encoding="utf-8"))
        state["final"]["config_sha256"] = hashlib.sha256((smoke / "locked.yaml").read_bytes()).hexdigest()
        (smoke / "state.json").write_text(json.dumps(state), encoding="utf-8")

        body = overview(client)
        entry = next(e for e in body["locked_policies"] if e["calibration_run_id"] == "smoke")
        assert entry["eligible"] is False
        assert entry["ineligible_reason"]

        refused = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "smoke"})
        assert refused.status_code == 409

        # The untouched run still activates.
        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text


def test_template_shape_with_shared_translator_and_judge_candidate_is_eligible(cal_env):
    with TestClient(app) as client:
        calibrate_to_locked(client, "pilot")
        pilot = cal_env.root / "calibration" / "pilot"
        template = cal_env.root / "calibration" / "template-shape"
        template.mkdir()
        locked = yaml.safe_load((pilot / "locked.yaml").read_text(encoding="utf-8"))
        # Like default.yaml, one model is listed as both a translator and a judge candidate,
        # while list_combinations() filters overlapping panels out and the 4 seated roles are distinct.
        shared_candidate = dict(locked["calibration"]["judges"][0])
        locked["calibration"]["translators"].append(shared_candidate)
        (template / "locked.yaml").write_text(yaml.safe_dump(locked), encoding="utf-8")
        state = json.loads((pilot / "state.json").read_text(encoding="utf-8"))
        state["final"]["config_sha256"] = hashlib.sha256((template / "locked.yaml").read_bytes()).hexdigest()
        (template / "state.json").write_text(json.dumps(state), encoding="utf-8")

        body = overview(client)
        entry = next(e for e in body["locked_policies"] if e["calibration_run_id"] == "template-shape")
        assert entry["eligible"] is True
        assert entry["ineligible_reason"] is None

        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "template-shape"})
        assert activated.status_code == 200, activated.text
        assert activated.json()["production"]["active"] is True


def test_a_missing_api_key_refuses_activation_and_falls_back_on_restart(cal_env, monkeypatch):
    with TestClient(app) as client:
        calibrate_to_locked(client, "pilot")

    # A base config without models or calibration starts without any key.
    base = yaml.safe_load(cal_env.config_path.read_text(encoding="utf-8"))
    base.pop("models")
    base.pop("calibration")
    base_path = cal_env.root / "base.yaml"
    base_path.write_text(yaml.safe_dump(base), encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", base_path)
    monkeypatch.setattr(app_config.openai, "api_key", None)

    with TestClient(app) as client:
        refused = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert refused.status_code == 422, refused.text
        assert overview(client)["production"]["active"] is False

    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
    with TestClient(app) as client:
        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text
        policy_version = activated.json()["production"]["policy_version"]

    monkeypatch.setattr(app_config.openai, "api_key", None)
    with TestClient(app) as client:
        status = pipeline_status(client)
        assert status["capabilities"]["production"] is False
        assert status["active_policy_version"] is None
        body = overview(client)
        assert body["production"]["active"] is False
        assert body["production"]["ineligible_reason"]
        assert policy_version.startswith("cal-pilot-")


def test_active_runs_block_every_runtime_switch(cal_env):
    with TestClient(app) as client:
        calibrate_to_locked(client, "pilot")
        created = client.post(f"{PROMPTS_URL}/translation", json={"content": "Translate well."})
        assert created.status_code == 201, created.text

        # A dry run holds the runtime while it waits on a model call.
        cal_env.gate.pause = True
        start_run(client, cal_env, "gate-run")
        assert cal_env.gate.entered.wait(5)

        switched = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 2})
        assert switched.status_code == 409
        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 409
        atomic = client.post(
            f"{PROMPTS_URL}/translation",
            json={"content": "Third wording.", "activate": True},
        )
        assert atomic.status_code == 409

        cal_env.gate.pause = False
        cal_env.gate.release.set()
        assert wait_run(client, "gate-run")["status"] == "completed"

        # The blocked create persisted nothing.
        body = overview(client)
        assert [v["version"] for v in version_summaries(body, "translation")] == [1, 2]

        # With no active run the same requests succeed.
        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text

        # A production run blocks deactivation and prompt switches too.
        cal_env.gate.entered.clear()
        cal_env.gate.release.clear()
        cal_env.gate.pause = True
        start_run(client, cal_env, "gate-run-2", mode="production")
        assert cal_env.gate.entered.wait(5)

        deactivated = client.post(f"{PROMPTS_URL}/production/deactivate", json={})
        assert deactivated.status_code == 409
        switched = client.put(
            f"{PROMPTS_URL}/active",
            json={"translation_version": 2},
        )
        assert switched.status_code == 409

        cal_env.gate.pause = False
        cal_env.gate.release.set()
        assert wait_run(client, "gate-run-2")["status"] == "completed"
        deactivated = client.post(f"{PROMPTS_URL}/production/deactivate", json={})
        assert deactivated.status_code == 200, deactivated.text


def test_console_production_wins_over_saved_model_choices_and_deactivate_restores_them(cal_env):
    with TestClient(app) as client:
        # Save a model choice in Settings before calibrating.
        saved = client.put(SETTINGS_URL, json={"choices": {"translation": "omega"}})
        assert saved.status_code == 200, saved.text
        start_run(client, cal_env, "trial-before")
        assert wait_run(client, "trial-before")["status"] == "completed"
        assert read_run_policy(cal_env, "trial-before", "translation")["model"] == "openai:omega"

        calibrate_to_locked(client, "pilot")
        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text
        locked_model = yaml.safe_load(
            (cal_env.root / "calibration" / "pilot" / "locked.yaml").read_text(encoding="utf-8")
        )["models"]["translation"]["model"]
        assert locked_model != "openai:omega"

        # Console production overrides model-choices.json on live runs and after restart.
        start_run(client, cal_env, "prod-run-1", mode="production")
        assert wait_run(client, "prod-run-1")["status"] == "completed"
        assert read_run_policy(cal_env, "prod-run-1", "translation", mode="production")["model"] == locked_model

    with TestClient(app) as client:
        assert pipeline_status(client)["capabilities"]["production"] is True
        start_run(client, cal_env, "prod-run-2", mode="production")
        assert wait_run(client, "prod-run-2")["status"] == "completed"
        assert read_run_policy(cal_env, "prod-run-2", "translation", mode="production")["model"] == locked_model

        # Deactivating production restores model-choices.json for subsequent trial runs.
        deactivated = client.post(f"{PROMPTS_URL}/production/deactivate", json={})
        assert deactivated.status_code == 200, deactivated.text
        start_run(client, cal_env, "trial-after")
        assert wait_run(client, "trial-after")["status"] == "completed"
        assert read_run_policy(cal_env, "trial-after", "translation")["model"] == "openai:omega"


def test_saving_settings_turns_console_production_off_immediately(cal_env):
    with TestClient(app) as client:
        calibrate_to_locked(client, "pilot")
        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text

        saved = client.put(SETTINGS_URL, json={"choices": {"translation": "omega"}})
        assert saved.status_code == 200, saved.text
        assert pipeline_status(client)["capabilities"]["production"] is False
        assert pipeline_status(client)["active_policy_version"] is None

        start_run(client, cal_env, "after-settings")
        assert wait_run(client, "after-settings")["status"] == "completed"
        assert read_run_policy(cal_env, "after-settings", "translation")["model"] == "openai:omega"

    # Production stays off across a restart.
    with TestClient(app) as client:
        assert pipeline_status(client)["capabilities"]["production"] is False
        body = overview(client)
        assert body["production"]["active"] is False
        assert body["production"]["calibration_run_id"] is None


def test_a_settings_save_preserves_the_active_prompt_override(api_env):
    with TestClient(app) as client:
        created = client.post(f"{PROMPTS_URL}/translation", json={"content": "Translate well."})
        assert created.status_code == 201, created.text
        activated = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 2})
        assert activated.status_code == 200, activated.text

        saved = client.put(SETTINGS_URL, json={"choices": {"translation": "translator-2"}})
        assert saved.status_code == 200, saved.text
        assert overview(client)["translation"]["active_version"] == 2

        # A new run uses both the saved model choice and the overridden prompt.
        start_run(client, api_env, "override-run")
        assert wait_run(client, "override-run")["status"] == "completed"
        policy = read_run_policy(api_env, "override-run", "translation")
        assert policy["model"] == "openai:translator-2"
        assert policy["prompt"] == "Translate well."


def test_corrupt_artifacts_do_not_crash_startup_or_discovery(cal_env):
    bad_yaml_dir = cal_env.root / "calibration" / "bad-yaml"
    bad_yaml_dir.mkdir(parents=True)
    (bad_yaml_dir / "locked.yaml").write_text(":::invalid: [yaml\n", encoding="utf-8")

    bad_state_dir = cal_env.root / "calibration" / "bad-state"
    bad_state_dir.mkdir(parents=True)
    (bad_state_dir / "state.json").write_text("[1, 2, 3]", encoding="utf-8")
    (bad_state_dir / "locked.yaml").write_text(
        yaml.safe_dump(cal_env.workspace.config.model_dump(mode="json", exclude_none=True)),
        encoding="utf-8",
    )

    prompts_dir = cal_env.root / "prompts"
    prompts_dir.mkdir(parents=True)
    (prompts_dir / "registry.json").write_text("", encoding="utf-8")
    (prompts_dir / "active.json").write_text("{corrupt", encoding="utf-8")

    with TestClient(app) as client:
        body = overview(client)
        assert body["translation"]["active_version"] == 1
        assert body["production"]["active"] is False
        by_id = {item["calibration_run_id"]: item for item in body["locked_policies"]}
        assert by_id["bad-yaml"]["eligible"] is False
        assert by_id["bad-state"]["eligible"] is False
        bad_activate = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "bad-yaml"})
        assert bad_activate.status_code == 409

    # Corrupt files are moved aside for recovery rather than silently overwritten.
    assert list(prompts_dir.glob("registry.json.corrupt-*"))
    assert list(prompts_dir.glob("active.json.corrupt-*"))

    # An I/O error (such as a directory where registry.json sits) propagates instead of wiping prompts.
    unreadable_root = cal_env.root / "unreadable-prompts"
    (unreadable_root / "registry.json").mkdir(parents=True)
    with pytest.raises(OSError):
        PromptStore(unreadable_root).load_registry()


def test_final_held_out_metrics_appear_on_prompt_details_and_same_prompt_keeps_production(cal_env):
    with TestClient(app) as client:
        created = client.post(f"{PROMPTS_URL}/translation", json={"content": "Translate carefully.", "activate": True})
        assert created.status_code == 201, created.text

        calibrate_to_locked(client, "pilot")
        translation_detail = client.get(f"{PROMPTS_URL}/translation/2").json()
        validation_detail = client.get(f"{PROMPTS_URL}/validation/1").json()
        assert {"grid", "final"} <= {row["phase"] for row in translation_detail["translation_evaluation_metrics"]}
        assert {"grid", "final"} <= {row["phase"] for row in validation_detail["validation_evaluation_metrics"]}

        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text
        # Re-selecting the exact locked prompt keeps console production active.
        same = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 2})
        assert same.status_code == 200, same.text
        assert same.json()["production"]["active"] is True

        # Selecting a different prompt turns console production off immediately.
        different = client.put(f"{PROMPTS_URL}/active", json={"translation_version": 1})
        assert different.status_code == 200, different.text
        assert different.json()["production"]["active"] is False


def test_deactivate_and_settings_save_clear_a_pending_fallback_lock(cal_env, monkeypatch):
    with TestClient(app) as client:
        calibrate_to_locked(client, "pilot")
        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text

    # Restart on a base YAML without models or env key: production falls back with a pending run ID.
    base = yaml.safe_load(cal_env.config_path.read_text(encoding="utf-8"))
    base.pop("models")
    base.pop("calibration")
    base_path = cal_env.root / "base-fallback.yaml"
    base_path.write_text(yaml.safe_dump(base), encoding="utf-8")
    monkeypatch.setattr(app_config.pipeline, "config_path", base_path)
    monkeypatch.setattr(app_config.openai, "api_key", None)

    with TestClient(app) as client:
        assert overview(client)["production"]["ineligible_reason"]
        # Deactivate clears the pending lock ID and its fallback notice.
        cleared = client.post(f"{PROMPTS_URL}/production/deactivate", json={})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["production"]["active"] is False
        assert cleared.json()["production"]["ineligible_reason"] is None

    # Re-activate with key, then restart with a tampered lock and save a Settings choice.
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
    with TestClient(app) as client:
        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text
        locked_path = cal_env.root / "calibration" / "pilot" / "locked.yaml"
        locked_path.write_text(locked_path.read_text(encoding="utf-8") + "\n# tamper\n", encoding="utf-8")

    monkeypatch.setattr(app_config.pipeline, "config_path", cal_env.config_path)
    with TestClient(app) as client:
        assert overview(client)["production"]["ineligible_reason"]
        saved = client.put(SETTINGS_URL, json={"choices": {"translation": "omega"}})
        assert saved.status_code == 200, saved.text
        assert overview(client)["production"]["active"] is False
        assert overview(client)["production"]["ineligible_reason"] is None


def test_overlay_keeps_images_root_pin_stable_and_explicit_cli_config_skips_console_production(cal_env):
    images_dir = cal_env.root / "imgs"
    images_dir.mkdir()

    with TestClient(app) as client:
        calibrate_to_locked(client, "pilot")
        raw = yaml.safe_load(cal_env.config_path.read_text(encoding="utf-8"))
        raw["validation"]["images_root"] = str(images_dir)
        cal_env.config_path.write_text(yaml.safe_dump(raw), encoding="utf-8")
        pilot = cal_env.root / "calibration" / "pilot"
        locked = yaml.safe_load((pilot / "locked.yaml").read_text(encoding="utf-8"))
        locked["validation"]["images_root"] = "../../imgs"
        (pilot / "locked.yaml").write_text(yaml.safe_dump(locked), encoding="utf-8")
        state = json.loads((pilot / "state.json").read_text(encoding="utf-8"))
        state["final"]["config_sha256"] = hashlib.sha256((pilot / "locked.yaml").read_bytes()).hexdigest()
        (pilot / "state.json").write_text(json.dumps(state), encoding="utf-8")

        activated = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "pilot"})
        assert activated.status_code == 200, activated.text

        yaml_config = load_pipeline_config(cal_env.config_path)
        prompt_store = PromptStore(cal_env.root / "prompts")
        env_keys = {"openai": SecretStr("test-key")}

        # Overlaid locked config preserves the YAML images_root string and calibration section.
        resolved = resolve_active_config(yaml_config, yaml_config, prompt_store, env_keys)
        assert resolved.active_locked_run_id == "pilot"
        assert str(resolved.config.validation.images_root) == str(yaml_config.validation.images_root)
        assert resolved.config.calibration == yaml_config.calibration


def test_concurrent_settings_save_and_prompt_switch_stay_consistent(api_env):
    """MF1: overlapping Settings.save_models and PromptsService.activate_prompts serialize on runtimes.lock."""
    import asyncio

    from src.prompts.schema import ActivatePromptsInput
    from src.settings.schema import ModelsSettingsInput

    with TestClient(app) as client:
        created = client.post(f"{PROMPTS_URL}/translation", json={"content": "Concurrent prompt v2."})
        assert created.status_code == 201, created.text

        runtimes = app.state.runtimes
        original_build = runtimes.build

        async def slow_build(*args, **kwargs):
            await asyncio.sleep(0.05)
            return await original_build(*args, **kwargs)

        runtimes.build = slow_build
        try:

            async def run_both():
                await asyncio.gather(
                    app.state.settings.save_models(ModelsSettingsInput(choices={"translation": "translator-2"})),
                    app.state.prompts.activate_prompts(ActivatePromptsInput(translation_version=2)),
                )

            asyncio.run(run_both())
        finally:
            runtimes.build = original_build

        # Both changes must survive on the live runtime and after a restart.
        live = app.state.runtimes.current.config
        assert live.models["translation"].model == "openai:translator-2"
        assert live.translation.prompt == "Concurrent prompt v2."

    with TestClient(app) as client:
        restarted = app.state.runtimes.current.config
        assert restarted.models["translation"].model == "openai:translator-2"
        assert restarted.translation.prompt == "Concurrent prompt v2."


def test_legacy_round_does_not_credit_edited_yaml_validation_prompt(cal_env):
    """SF5: a legacy round whose prompts_sha256 disagrees with an edited YAML prompt stays unattributed."""
    with TestClient(app) as client:
        complete_step(client, "legacy-edit", "refine")
        state_path = cal_env.root / "calibration" / "legacy-edit" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        for round_ in state["rounds"]:
            for key in (
                "translation_prompt",
                "validation_prompt",
                "translation_prompt_sha256",
                "validation_prompt_sha256",
            ):
                round_.pop(key, None)
        state_path.write_text(json.dumps(state), encoding="utf-8")

    # Edit the YAML validation prompt before restarting.
    raw = yaml.safe_load(cal_env.config_path.read_text(encoding="utf-8"))
    raw["validation"]["judge_prompt"] = "Brand new judge prompt that never ran."
    cal_env.config_path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with TestClient(app) as client:
        body = overview(client)
        yaml_v = next(v for v in version_summaries(body, "validation") if v["is_yaml"])
        detail = client.get(f"{PROMPTS_URL}/validation/{yaml_v['version']}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["validation_refine_metrics"] == []


def test_prompt_detail_handles_run_without_started_at(api_env):
    """SF6: a checkpoint with started_at=null still renders in version detail without 500."""
    with TestClient(app) as client:
        start_run(client, api_env, "no-start-time")
        assert wait_run(client, "no-start-time")["status"] == "completed"
        cp_path = api_env.root / "api-runs" / "no-start-time.json"
        cp = json.loads(cp_path.read_text(encoding="utf-8"))
        cp["summary"]["started_at"] = None
        cp_path.write_text(json.dumps(cp), encoding="utf-8")
        (api_env.root / "api-runs" / "no-start-time.lock").unlink(missing_ok=True)

        detail = client.get(f"{PROMPTS_URL}/translation/1")
        assert detail.status_code == 200, detail.text
        run = next(r for r in detail.json()["runs"] if r["run_id"] == "no-start-time")
        assert run["started_at"] is None


def test_final_without_failures_key_is_ineligible(cal_env):
    with TestClient(app) as client:
        calibrate_to_locked(client, "pilot")
        pilot = cal_env.root / "calibration" / "pilot"
        malformed = cal_env.root / "calibration" / "missing-failures"
        malformed.mkdir()
        (malformed / "locked.yaml").write_text((pilot / "locked.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        state = json.loads((pilot / "state.json").read_text(encoding="utf-8"))
        state["final"].pop("failures")
        (malformed / "state.json").write_text(json.dumps(state), encoding="utf-8")

        body = overview(client)
        entry = next(e for e in body["locked_policies"] if e["calibration_run_id"] == "missing-failures")
        assert entry["eligible"] is False
        assert entry["ineligible_reason"]
        refused = client.post(f"{PROMPTS_URL}/production/activate", json={"calibration_run_id": "missing-failures"})
        assert refused.status_code == 409
