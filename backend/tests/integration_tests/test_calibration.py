"""Integration tests for CalibrationService with fake models."""

import asyncio
import csv
import fcntl
import json
from collections import Counter
from pathlib import Path

import duckdb
import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from src.app_config import PipelineConfig, app_config, load_pipeline_config
from src.calibration import __main__ as calibration_commands
from src.calibration.run_directory import RunDirectory
from src.calibration.schema import CalibrationError
from src.calibration.service import CalibrationService
from src.main import app

PAIR_COUNT = 40
MODEL_NAMES = ("alpha", "omega", "beta", "gamma", "delta", "luna", "sage")


class World:
    """Fake translators and judges. A test changes their behaviour and reads what they were paid for."""

    def __init__(self) -> None:
        self.paid: list[tuple[str, str]] = []
        self.flawed_translators = {"alpha", "omega", "luna"}
        self.flawed_every = 2
        self.judges_pass_everything = False
        self.invalid_translators: set[str] = set()
        self.calls_until_failure: int | None = None

    def build_models(self, config: PipelineConfig) -> dict[str, FunctionModel]:
        # The model name is the configured one, so that equal models share cache keys as real ones do.
        return {
            candidate.name: FunctionModel(self._answer_as(candidate.name), model_name=candidate.model)
            for candidate in config.calibration.list_candidates()
        }

    def _answer_as(self, name: str):
        async def answer(messages: list, info: AgentInfo) -> ModelResponse:
            payload = json.loads(messages[-1].parts[-1].content)
            if self.calls_until_failure is not None:
                if self.calls_until_failure == 0:
                    raise ModelAPIError(name, "provider is down")
                self.calls_until_failure -= 1
            self.paid.append((name, json.dumps(payload, sort_keys=True)))
            judging = "question_vietnamese" in payload
            output = self._judge(payload) if judging else self._translate(name, payload)
            usage = RequestUsage(input_tokens=1000, output_tokens=100)
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, output)], usage=usage)

        return answer

    def _translate(self, name: str, payload: dict) -> dict:
        if name in self.invalid_translators:
            return {"unexpected": "shape"}
        number = int(payload["answer_english"].split()[-1])
        question, answer = self.expected_translation(name, number)
        flawed = name in self.flawed_translators and number % self.flawed_every == 0
        if flawed and "repair_feedback" not in payload:
            answer += " sai"
        return {"question_vietnamese": question, "answer_vietnamese": answer}

    @staticmethod
    def expected_translation(name: str, number: int) -> tuple[str, str]:
        lead = "Câu hỏi về" if name != "omega" else "Hỏi về"
        return f"{lead} mẫu {number} là gì?", f"Bệnh số {number}"

    def _judge(self, payload: dict) -> dict:
        number = int(payload["answer_english"].split()[-1])
        translation = payload["question_vietnamese"], payload["answer_vietnamese"]
        correct = translation in {self.expected_translation(name, number) for name in MODEL_NAMES}
        if correct or self.judges_pass_everything:
            return {"vote": "pass", "reason": "Đúng", "correction": None}
        return {"vote": "fail", "reason": "Sai", "correction": f"Bệnh số {number}"}


class Workspace:
    """A calibration run in a temporary folder, with the person who grades the sheets."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.world = World()
        self.run_directory = root / "calibration" / "run1"
        self._write_source()
        (root / "glossary.csv").write_text("source,target\ntea,chè\n", encoding="utf-8")
        self.config = self.build_config()

    def _write_source(self) -> None:
        rows = [
            (f"p{n:02}", f"img{n:02}", f"leaf{n:02}", "train", "diagnosis", f"What is sample {n}?", f"Disease {n}")
            for n in range(1, PAIR_COUNT + 1)
        ]
        with duckdb.connect() as connection:
            connection.execute(
                "CREATE TABLE pairs (qa_id VARCHAR, image_id VARCHAR, split_group_id VARCHAR, split VARCHAR,"
                " question_category VARCHAR, question VARCHAR, answer VARCHAR, crop VARCHAR DEFAULT 'tea',"
                " disease VARCHAR DEFAULT 'rust', category VARCHAR DEFAULT 'disease',"
                " severity VARCHAR DEFAULT 'mild')"
            )
            connection.executemany(
                "INSERT INTO pairs (qa_id, image_id, split_group_id, split, question_category, question, answer)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            connection.execute(f"COPY pairs TO '{self.root / 'curated.parquet'}' (FORMAT parquet)")

    def build_config(
        self, *, translation_prompt: str = "Translate.", recall_floor: float = 0.4, translators=("alpha", "omega")
    ) -> PipelineConfig:
        def candidate(name: str) -> dict:
            price = {"alpha": 1.0, "omega": 2.0}.get(name, 1.0)
            return {"name": name, "model": f"openai:{name}", "input_price": price, "output_price": price}

        judges = [candidate(name) for name in ("beta", "gamma", "delta")]
        return PipelineConfig.model_validate(
            {
                "providers": {"openai": {"settings": {"openai_store": False}}},
                "glossary": {"path": str(self.root / "glossary.csv"), "version": "terms-1"},
                "translation": {
                    "source": str(self.root / "curated.parquet"),
                    "policy_version": "draft",
                    "prompt": translation_prompt,
                },
                "translation_rules": {"english_words": ["leaf"]},
                "validation": {"policy_version": "val-draft", "judge_roles": ["a"], "judge_prompt": "Judge."},
                "calibration": {
                    "translators": [candidate(name) for name in translators],
                    "judges": judges,
                    "held_out_share": 0.25,
                    "fold_count": 3,
                    "seed": 1,
                    "bootstrap_resamples": 200,
                    "min_pass_votes_options": [2, 3],
                    "baseline": {"translator": candidate("luna"), "judges": [candidate("luna")] * 3},
                    "refinement_models": {"translator": candidate("sage"), "judges": judges},
                    "refinement_sample_size": 6,
                    "thresholds": {
                        "agreement_floor": 0.8,
                        "recall_floor": recall_floor,
                        "missed_error_ceiling": 0.3,
                        "human_share_ceiling": 0.2,
                        "recall_margin": 0.1,
                        "missed_error_margin": 0.1,
                        "refinement_error_ceiling": 0.1,
                    },
                },
            }
        )

    def run(self, command: str) -> str:
        models = self.world.build_models(self.config)
        service = CalibrationService(self.config, models, RunDirectory(self.root / "calibration", "run1"))
        return asyncio.run(getattr(service, command)())

    def grade(self, sheet: str, has_error=lambda row: "sai" in row["answer_vietnamese"]) -> None:
        path = self.run_directory / sheet
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        for row in rows:
            row["has_error"] = "yes" if has_error(row) else "no"
        with path.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

    def complete(self, command: str, sheet: str) -> str:
        self.run(command)
        self.grade(sheet)
        return self.run(command)

    def read_report(self) -> str:
        return (self.run_directory / "report.md").read_text(encoding="utf-8")

    def read_state(self) -> dict:
        return json.loads((self.run_directory / "state.json").read_text(encoding="utf-8"))


@pytest.fixture
def workspace(tmp_path) -> Workspace:
    return Workspace(tmp_path)


def test_refine_stops_for_grades_then_passes_the_round(workspace):
    first = workspace.run("refine")

    assert "refine-round-1.csv" in first
    workspace.grade("refine-round-1.csv")
    assert "passed" in workspace.run("refine")
    result = workspace.read_state()["rounds"][0]["result"]
    assert (result["kappa"], result["errors"]) == (1.0, {"numerator": 0, "denominator": 6})


def test_changed_prompts_start_a_new_round_on_new_pairs(workspace):
    workspace.complete("refine", "refine-round-1.csv")

    workspace.config = workspace.build_config(translation_prompt="Translate well.")

    with pytest.raises(CalibrationError, match="refinement round"):
        workspace.run("grid")
    assert "refine-round-2.csv" in workspace.run("refine")
    first, second = workspace.read_state()["rounds"]
    assert not set(first["pair_ids"]) & set(second["pair_ids"])


def test_cleanup_failure_stops_before_inference_and_can_be_retried(workspace):
    workspace.run("refine")
    workspace.grade("refine-round-1.csv")
    workspace.world.paid.clear()
    folder = workspace.run_directory / "runs" / "refine" / "round1"
    previous = folder.rename(folder.with_name("previous"))
    folder.symlink_to(previous, target_is_directory=True)

    with pytest.raises(CalibrationError, match="round1"):
        workspace.run("refine")

    assert not workspace.world.paid
    assert "round1" in workspace.read_report()
    assert (previous / "translations.jsonl").exists()
    folder.unlink()
    assert "passed" in workspace.run("refine")
    assert not workspace.world.paid


def test_changed_threshold_is_refused(workspace):
    workspace.run("refine")

    workspace.config = workspace.build_config(recall_floor=0.5)

    with pytest.raises(CalibrationError, match="calibration settings"):
        workspace.run("refine")


def test_full_path_locks_the_cheapest_candidate(workspace):
    workspace.complete("refine", "refine-round-1.csv")
    workspace.complete("grid", "grid.csv")

    message = workspace.complete("final", "final.csv")

    assert "locked.yaml" in message
    locked = load_pipeline_config(workspace.run_directory / "locked.yaml")
    # The final test does not test the saved prices, so the locked file must not carry them.
    assert "prices" not in yaml.safe_load((workspace.run_directory / "locked.yaml").read_text(encoding="utf-8"))
    assert "app" not in locked.model_fields_set
    assert locked.translation.policy_version == locked.validation.policy_version
    assert locked.translation.prompt == "Translate."
    assert locked.validation.judge_prompt == "Judge."
    assert locked.validation.min_pass_votes in (2, 3)
    assert {role: config.model for role, config in locked.models.items()} == {
        "translation": "openai:alpha",
        "judge_a": "openai:beta",
        "judge_b": "openai:gamma",
        "judge_c": "openai:delta",
    }
    assert locked.translation.source.resolve() == (workspace.root / "curated.parquet").resolve()
    report = workspace.read_report()
    assert "alpha_beta_delta_gamma" in report
    assert "costs more" in report
    assert "Reference gap: not measured" in report
    assert "repeated models" not in report
    assert not locked.validation.allow_same_model_as_translation


def test_no_candidate_stops_and_leaves_held_out_unopened(workspace):
    workspace.complete("refine", "refine-round-1.csv")
    workspace.world.judges_pass_everything = True

    message = workspace.complete("grid", "grid.csv")

    assert "No candidate" in message
    with pytest.raises(CalibrationError, match="no candidate"):
        workspace.run("final")
    assert not (workspace.run_directory / "held-out.json").exists()
    assert "No candidate" in workspace.read_report()


def test_failed_final_test_locks_nothing(workspace):
    workspace.complete("refine", "refine-round-1.csv")
    workspace.complete("grid", "grid.csv")
    workspace.world.judges_pass_everything = True
    workspace.world.flawed_every = 1

    message = workspace.complete("final", "final.csv")

    assert "failed" in message
    assert not (workspace.run_directory / "locked.yaml").exists()


def test_second_candidate_cannot_open_held_out(workspace):
    workspace.complete("refine", "refine-round-1.csv")
    workspace.complete("grid", "grid.csv")
    workspace.run("final")
    # New grades make every translation of the first candidate wrong, so the other translator wins.
    workspace.grade(
        "grid.csv", lambda row: row["question_vietnamese"].startswith("Câu") or "sai" in row["answer_vietnamese"]
    )
    workspace.run("grid")

    with pytest.raises(CalibrationError, match="another candidate"):
        workspace.run("final")


def test_final_checks_for_overlapping_groups_after_another_run_releases_the_lock(workspace):
    workspace.complete("refine", "refine-round-1.csv")
    workspace.complete("grid", "grid.csv")
    workspace.world.paid.clear()
    root = workspace.run_directory.parent
    other = root / "other"
    other.mkdir()
    pair_id = workspace.read_state()["division"]["held_out"][0]
    group = pair_id.replace("p", "leaf")

    with (root / ".held-out.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(CalibrationError, match="held-out"):
            workspace.run("final")
        (other / "held-out.json").write_text(json.dumps({"group_ids": [group]}), encoding="utf-8")

    with pytest.raises(CalibrationError, match="Another run opened"):
        workspace.run("final")
    assert not (workspace.run_directory / "held-out.json").exists()
    assert not workspace.world.paid


def test_interrupted_grid_pays_only_for_the_missing_calls(workspace, tmp_path_factory):
    clean = Workspace(tmp_path_factory.mktemp("clean"))
    for each in (clean, workspace):
        each.complete("refine", "refine-round-1.csv")
        each.world.paid.clear()
    clean.complete("grid", "grid.csv")

    workspace.world.calls_until_failure = 50
    with pytest.raises(CalibrationError, match="again"):
        workspace.run("grid")
    assert not (workspace.run_directory / "grid.csv").exists()
    workspace.world.calls_until_failure = None
    workspace.complete("grid", "grid.csv")

    assert Counter(workspace.world.paid) == Counter(clean.world.paid)
    costs = [[row["cost_per_pair"] for row in each.read_state()["grid"]["rows"]] for each in (workspace, clean)]
    assert costs[0] == costs[1]
    assert all(cost > 0 for cost in costs[0])


def test_judge_provider_error_stops_the_command(workspace):
    workspace.run("refine")
    # The six translations succeed, so the first failed call is a judge call.
    workspace.world.calls_until_failure = 6
    (workspace.run_directory / "responses.jsonl").unlink()

    with pytest.raises(CalibrationError, match="Run the command again"):
        workspace.run("refine")
    assert "provider is down" in workspace.read_report()


def test_invalid_translator_output_rejects_the_combination(workspace):
    workspace.complete("refine", "refine-round-1.csv")
    workspace.world.invalid_translators = {"alpha"}

    message = workspace.complete("grid", "grid.csv")

    assert "omega_beta_delta_gamma" in message
    rows = workspace.read_state()["grid"]["rows"]
    assert all("invalid output" in row["reason"] for row in rows if row["combination"].startswith("alpha"))


def test_equal_baseline_judges_vote_independently(workspace):
    workspace.complete("refine", "refine-round-1.csv")
    workspace.world.paid.clear()

    workspace.complete("grid", "grid.csv")

    baseline_votes = Counter(
        payload for name, payload in workspace.world.paid if name == "luna" and "question_type" in payload
    )
    assert set(baseline_votes.values()) == {3}
    assert [judge["judge"] for judge in workspace.read_state()["grid"]["judges"]] == [
        "beta",
        "delta",
        "gamma",
        "luna",
        "luna#2",
        "luna#3",
    ]


def test_sheets_show_no_model_and_no_vote(workspace):
    workspace.complete("refine", "refine-round-1.csv")
    workspace.run("grid")

    for sheet in ("refine-round-1.csv", "grid.csv"):
        content = (workspace.run_directory / sheet).read_text(encoding="utf-8-sig")
        header = content.splitlines()[0]
        assert (
            header
            == "item_id,pair_id,question_english,answer_english,question_vietnamese,answer_vietnamese,has_error,note"
        )
        assert not any(name in content for name in MODEL_NAMES)


@pytest.fixture
def pilot_config(workspace) -> Path:
    path = workspace.root / "pilot.yaml"
    config = workspace.config.model_dump(mode="json", exclude_none=True)
    config["app"] = {"title": "Pilot", "data_dir": "outputs"}
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


def test_locked_file_preserves_only_explicit_app_settings_and_uses_relative_paths(workspace, pilot_config):
    # The source YAML lists model options; the locked file carries them so the console offers the same list.
    config = yaml.safe_load(pilot_config.read_text(encoding="utf-8"))
    config["model_options"] = {"opt-a": {"model": "openai:alpha", "settings": {"thinking": "low"}}}
    pilot_config.write_text(yaml.safe_dump(config), encoding="utf-8")

    workspace.config = load_pipeline_config(pilot_config)
    workspace.complete("refine", "refine-round-1.csv")
    workspace.complete("grid", "grid.csv")
    workspace.complete("final", "final.csv")

    path = workspace.run_directory / "locked.yaml"
    locked = yaml.safe_load(path.read_text(encoding="utf-8"))

    assert str(workspace.root) not in json.dumps(locked)
    assert locked["app"] == {"title": "Pilot", "data_dir": "../../outputs"}
    assert load_pipeline_config(path).app.data_dir.resolve() == workspace.root / "outputs"
    assert locked["model_options"] == {"opt-a": {"model": "openai:alpha", "settings": {"thinking": "low"}}}


def test_command_builds_the_models_of_every_candidate_and_reports_a_refusal(
    workspace, pilot_config, monkeypatch, capsys
):
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
    monkeypatch.setattr(app_config.pipeline, "config_path", pilot_config)
    built = {}

    def build_fakes(provider_configs, role_configs, providers):
        built.update(role_configs)
        return workspace.world.build_models(workspace.config)

    monkeypatch.setattr(calibration_commands, "build_models", build_fakes)

    calibration_commands.main(["refine", "--run-id", "run1"])
    assert (workspace.root / "outputs" / "calibration" / "run1" / "refine-round-1.csv").is_file()
    monkeypatch.setattr(app_config.pipeline, "config_path", workspace.root / "missing.yaml")
    with pytest.raises(SystemExit, match="refinement round"):
        calibration_commands.main(["grid", "--config", str(pilot_config), "--run-id", "run1"])

    assert set(built) == set(MODEL_NAMES)
    assert "refine-round-1.csv" in capsys.readouterr().out


def test_held_out_groups_of_an_earlier_run_are_not_held_out_again(workspace):
    workspace.complete("refine", "refine-round-1.csv")
    workspace.complete("grid", "grid.csv")
    workspace.run("final")
    service = CalibrationService(
        workspace.config,
        workspace.world.build_models(workspace.config),
        RunDirectory(workspace.root / "calibration", "run2"),
    )

    asyncio.run(service.refine())

    state = json.loads((workspace.root / "calibration" / "run2" / "state.json").read_text(encoding="utf-8"))
    assert not set(state["division"]["held_out"]) & set(workspace.read_state()["division"]["held_out"])


def test_two_models_can_fill_every_role_when_the_config_allows_it(workspace):
    def candidate(name: str, model: str) -> dict:
        return {"name": name, "model": f"openai:{model}", "input_price": 1.0, "output_price": 1.0}

    # One model translates and also judges. Three equal candidates use the other model.
    judges = [candidate("alpha", "alpha")] + [candidate(name, "beta") for name in ("beta", "gamma", "delta")]
    calibration = workspace.config.calibration.model_dump(mode="json") | {
        "allow_same_model": True,
        "translators": [candidate("alpha", "alpha")],
        "judges": judges,
        "refinement_models": {"translator": candidate("sage", "alpha"), "judges": judges[1:]},
    }
    workspace.config = PipelineConfig.model_validate(
        workspace.config.model_dump(mode="json") | {"calibration": calibration}
    )
    workspace.complete("refine", "refine-round-1.csv")
    workspace.world.paid.clear()

    workspace.complete("grid", "grid.csv")

    # Each of the three equal candidates votes once on each translation, however many combinations seat it.
    votes = Counter(
        payload
        for name, payload in workspace.world.paid
        if name in ("beta", "gamma", "delta") and "question_type" in payload
    )
    assert set(votes.values()) == {3}
    workspace.complete("final", "final.csv")
    locked = load_pipeline_config(workspace.run_directory / "locked.yaml")
    translator = locked.models["translation"].model
    repeats = translator in {locked.models[role].model for role in locked.validation.judge_roles}
    assert locked.validation.allow_same_model_as_translation == repeats
    assert "repeated models" in workspace.read_report().split("## Sample")[0]


def test_console_runs_all_steps_with_blind_grading_and_resume(workspace, monkeypatch):
    config = workspace.root / "pilot.yaml"
    config.write_text(yaml.safe_dump(workspace.config.model_dump(mode="json", exclude_none=True, exclude={"app"})))
    monkeypatch.setattr(app_config.pipeline, "config_path", config)
    monkeypatch.setattr(app_config.pipeline, "data_dir", workspace.root)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))

    def build_fakes(providers, roles, clients):
        if not roles:
            return {}
        assert set(roles) == set(MODEL_NAMES)
        return workspace.world.build_models(workspace.config)

    monkeypatch.setattr("src.pipeline.runtime.build_models", build_fakes)
    url = "/api/v1/calibration/run1"
    with TestClient(app) as client:
        assert client.get("/api/v1/calibration/invalid.id").status_code == 422
        assert client.get(url).json()["status"] == "new"
        assert not workspace.run_directory.exists()
        assert client.post(f"{url}/final", json={}).status_code == 409
        assert client.post(f"{url}/refine").status_code == 415
        assert not workspace.world.paid
        workspace.world.calls_until_failure = 1
        assert client.post(f"{url}/refine", json={}).status_code == 502
        workspace.world.calls_until_failure = None
        first_call = workspace.world.paid[0]
        for step in ("refine", "grid", "final"):
            response = client.post(f"{url}/{step}", json={})
            assert response.status_code == 200, response.text
            run = response.json()
            assert run["status"] == "waiting_for_grades"
            assert run["step"] == step
            assert client.get(url).json() == run
            assert not run["report"] and not run["candidate"]
            assert client.post(f"{url}/{step}", json={}).status_code == 409
            sheet = run["sheet"]
            assert set(sheet) == {"items", "revision"}
            assert set(sheet["items"][0]) == {
                "item_id",
                "pair_id",
                "question_english",
                "answer_english",
                "question_vietnamese",
                "answer_vietnamese",
                "has_error",
                "note",
            }
            grades = [
                {"item_id": row["item_id"], "has_error": "sai" in row["answer_vietnamese"], "note": "=1+2"}
                for row in sheet["items"]
            ]
            body = {"revision": sheet["revision"], "grades": grades}
            assert client.put(f"{url}/grades", json={**body, "grades": grades[:-1]}).status_code == 422
            assert client.get(url).json() == run
            assert client.put(f"{url}/grades", json=body).json()["status"] == "ready"
            assert client.put(f"{url}/grades", json=body).status_code == 409
            assert client.get(url).json()["step"] == step
            result = client.post(f"{url}/{step}", json={})
            assert result.status_code == 200, result.text
        assert workspace.world.paid.count(first_call) == 1
        locked = client.get(url).json()
        assert locked["status"] == "locked"
        assert locked["candidate"] and "Calibration report" in locked["report"]
        assert (
            locked["policy_version"]
            == load_pipeline_config(workspace.run_directory / "locked.yaml").translation.policy_version
        )
        assert client.post(f"{url}/grid", json={}).status_code == 409


def test_console_without_calibration_settings():
    with TestClient(app) as client:
        url = "/api/v1/calibration/run1"
        assert client.get(url).status_code == 503
        headers = {"Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "PUT"}
        assert (
            client.options(url + "/grades", headers=headers).headers["access-control-allow-origin"] == headers["Origin"]
        )
        headers["Origin"] = "https://other.invalid"
        assert client.options(url + "/grades", headers=headers).status_code == 400


def test_console_pins_only_the_confirmed_pairs(workspace, monkeypatch):
    config = workspace.root / "pilot.yaml"
    config.write_text(yaml.safe_dump(workspace.config.model_dump(mode="json", exclude_none=True, exclude={"app"})))
    monkeypatch.setattr(app_config.pipeline, "config_path", config)
    monkeypatch.setattr(app_config.pipeline, "data_dir", workspace.root)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
    monkeypatch.setattr("src.pipeline.runtime.build_models", lambda *_: workspace.world.build_models(workspace.config))
    with TestClient(app) as client:
        dataset = client.post(
            "/api/v1/datasets/import",
            content=(workspace.root / "curated.parquet").read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        ).json()
        criteria = dict(dataset_id=dataset["dataset_id"], sample_size=20, seed=7, method="random")
        selection = client.post("/api/v1/selections", json=criteria).json()
        selection_id = selection["selection_id"]
        url = "/api/v1/calibration/run1"
        response = client.post(f"{url}/refine", params={"selection_id": selection_id}, json={})
        assert response.status_code == 200, response.text
        assert client.get(url).json() == response.json()
        assert client.get(url, params={"selection_id": "0" * 64}).status_code == 409
        division = json.loads((workspace.run_directory / "state.json").read_text())["division"]
        used = set(division["held_out"]).union(*division["folds"])
        assert len(used) == 20
        assert used == set(app.state.datasets.get_selection(selection_id).pair_ids)


def test_calibration_run_from_selection_does_not_block_soft_delete(workspace, monkeypatch):
    """AC 1: A calibration run pinned to a selection does not block the soft delete."""
    config = workspace.root / "pilot.yaml"
    config.write_text(yaml.safe_dump(workspace.config.model_dump(mode="json", exclude_none=True, exclude={"app"})))
    monkeypatch.setattr(app_config.pipeline, "config_path", config)
    monkeypatch.setattr(app_config.pipeline, "data_dir", workspace.root)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
    monkeypatch.setattr("src.pipeline.runtime.build_models", lambda *_: workspace.world.build_models(workspace.config))
    with TestClient(app) as client:
        dataset = client.post(
            "/api/v1/datasets/import",
            content=(workspace.root / "curated.parquet").read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        ).json()
        selection = client.post(
            "/api/v1/selections",
            json={"dataset_id": dataset["dataset_id"], "sample_size": 20, "seed": 7, "method": "random"},
        ).json()
        url = "/api/v1/calibration/run1"
        response = client.post(f"{url}/refine", params={"selection_id": selection["selection_id"]}, json={})
        assert response.status_code == 200, response.text

        response = client.delete(f"/api/v1/datasets/{dataset['dataset_id']}")
        assert response.status_code == 200, response.text
        assert client.get("/api/v1/datasets").json() == []


def test_calibration_run_on_configured_file_does_not_block_dataset_delete(workspace, monkeypatch):
    """A calibration run on a configured file (not a dataset selection) does not block delete."""
    config = workspace.root / "pilot.yaml"
    config.write_text(yaml.safe_dump(workspace.config.model_dump(mode="json", exclude_none=True, exclude={"app"})))
    monkeypatch.setattr(app_config.pipeline, "config_path", config)
    monkeypatch.setattr(app_config.pipeline, "data_dir", workspace.root)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
    monkeypatch.setattr("src.pipeline.runtime.build_models", lambda *_: workspace.world.build_models(workspace.config))
    with TestClient(app) as client:
        # Start a calibration run without a selection_id (uses the configured source file).
        url = "/api/v1/calibration/run1"
        response = client.post(f"{url}/refine", json={})
        assert response.status_code == 200, response.text

        # Import a separate dataset that no calibration run references.
        dataset = client.post(
            "/api/v1/datasets/import",
            content=(workspace.root / "curated.parquet").read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        ).json()
        response = client.delete(f"/api/v1/datasets/{dataset['dataset_id']}")
        assert response.status_code == 200, response.text


def _setup_calibration_client(workspace, monkeypatch):
    """Patch the app config and model factory for calibration tests through HTTP."""
    config = workspace.root / "pilot.yaml"
    config.write_text(yaml.safe_dump(workspace.config.model_dump(mode="json", exclude_none=True, exclude={"app"})))
    monkeypatch.setattr(app_config.pipeline, "config_path", config)
    monkeypatch.setattr(app_config.pipeline, "data_dir", workspace.root)
    monkeypatch.setattr(app_config.openai, "api_key", SecretStr("test-key"))
    monkeypatch.setattr("src.pipeline.runtime.build_models", lambda *_: workspace.world.build_models(workspace.config))


def test_new_calibration_on_deleted_dataset_returns_409(workspace, monkeypatch):
    """AC 3: The first calibration step on a deleted dataset is refused with a conflict."""
    _setup_calibration_client(workspace, monkeypatch)
    with TestClient(app) as client:
        dataset = client.post(
            "/api/v1/datasets/import",
            content=(workspace.root / "curated.parquet").read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        ).json()
        selection = client.post(
            "/api/v1/selections",
            json={"dataset_id": dataset["dataset_id"], "sample_size": 20, "seed": 7, "method": "random"},
        ).json()
        response = client.delete(f"/api/v1/datasets/{dataset['dataset_id']}")
        assert response.status_code == 200, response.text

        url = "/api/v1/calibration/run1"
        response = client.post(f"{url}/refine", params={"selection_id": selection["selection_id"]}, json={})
        assert response.status_code == 409
        assert "deleted" in response.json()["detail"].lower()


def test_later_calibration_step_on_deleted_dataset_works(workspace, monkeypatch):
    """AC 2: A later calibration step on a deleted dataset continues to work."""
    _setup_calibration_client(workspace, monkeypatch)
    with TestClient(app) as client:
        dataset = client.post(
            "/api/v1/datasets/import",
            content=(workspace.root / "curated.parquet").read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
        ).json()
        selection = client.post(
            "/api/v1/selections",
            json={"dataset_id": dataset["dataset_id"], "sample_size": 20, "seed": 7, "method": "random"},
        ).json()
        url = "/api/v1/calibration/run1"
        # First step: refine, paid and waiting for grades.
        first = client.post(f"{url}/refine", params={"selection_id": selection["selection_id"]}, json={})
        assert first.status_code == 200, first.text
        assert first.json()["status"] == "waiting_for_grades"
        sheet = first.json()["sheet"]

        # Delete the dataset while the calibration run is in progress.
        response = client.delete(f"/api/v1/datasets/{dataset['dataset_id']}")
        assert response.status_code == 200, response.text

        # Submit grades and run the next refine round: it still works on the deleted dataset.
        grades = [
            {"item_id": row["item_id"], "has_error": "sai" in row["answer_vietnamese"], "note": ""}
            for row in sheet["items"]
        ]
        body = {"revision": sheet["revision"], "grades": grades}
        assert client.put(f"{url}/grades", json=body).status_code == 200
        response = client.post(f"{url}/refine", json={})
        assert response.status_code == 200, response.text
