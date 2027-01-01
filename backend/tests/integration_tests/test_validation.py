"""Integration tests for ValidationService and POST /api/v1/validation."""

import fcntl
import json
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from conftest import interrupt_policy_write
from fastapi.testclient import TestClient
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from src.app_config import app_config
from src.main import app
from src.runs.store import RunStore
from src.translation.glossary import GlossarySettings
from src.translation.schema import TranslatedPair
from src.validation.rules import TranslationRuleSettings
from src.validation.schema import JudgeVote, PersistedRuleFlag, ValidationSettings
from src.validation.service import ValidationService

URL = "/api/v1/validation"


def _make_pair(
    pair_id: str,
    *,
    run_id: str = "run1",
    batch_id: str = "pilot",
    attempt: int = 1,
    question_vi: str = "Đây là bệnh gì?",
    answer_vi: str = "Đốm lá đỏ",
    repair_feedback: str | None = None,
) -> TranslatedPair:
    return TranslatedPair(
        run_id=run_id,
        batch_id=batch_id,
        pair_id=pair_id,
        image_id=f"img-{pair_id}",
        image_reference=f"img-{pair_id}",
        group_id=f"grp-{pair_id}",
        split="validation",
        question_type="diagnosis",
        question_english="What disease is this?",
        answer_english="Red leaf spot",
        question_vietnamese=question_vi,
        answer_vietnamese=answer_vi,
        labels={"crop": "tea", "disease": "red leaf spot", "category": "disease", "severity": "UNKNOWN"},
        attempt=attempt,
        repair_feedback=repair_feedback,
    )


def _write_translation_run(runs_dir: Path, pairs: list[TranslatedPair], run_id: str = "run1") -> Path:
    directory = runs_dir / run_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "translation-policy.json").write_text(json.dumps({"policy_version": "t-v1"}), encoding="utf-8")
    content = "".join(pair.model_dump_json(exclude_none=True) + "\n" for pair in pairs)
    (directory / "translations.jsonl").write_text(content, encoding="utf-8")
    return directory


def _pass_vote(role: str) -> JudgeVote:
    return JudgeVote(role=role, model=f"openai:{role}", status="valid", vote="pass", reason="Accurate")


def _fail_vote(role: str, correction: str | None = "Sửa lại") -> JudgeVote:
    return JudgeVote(
        role=role,
        model=f"openai:{role}",
        status="valid",
        vote="fail",
        reason="Term mismatch",
        correction=correction,
    )


@pytest.fixture
def validation_env(tmp_path):
    glossary_path = tmp_path / "glossary.csv"
    glossary_path.write_text("source,target\ntea,chè\nred leaf spot,đốm lá đỏ\nfoliage,lá\n", encoding="utf-8")
    runs_dir = tmp_path / "runs"
    settings = ValidationSettings(
        policy_version="val-v1",
        judge_roles=("judge_a", "judge_b", "judge_c"),
        judge_prompt="Judge the translation.",
    )
    rule_settings = TranslationRuleSettings(english_words=frozenset({"leaf", "spot"}))
    glossary = GlossarySettings(path=glossary_path, version="terms-1")

    state = {
        "judge_calls": [],
        "repair_calls": [],
        "votes_by_key": {},
        "repair_error": None,
    }

    class Judges:
        metadata = {role: {"model": f"openai:{role}", "provider": "openai"} for role in settings.judge_roles}

        async def evaluate(self, pair, _glossary, warning_flags):
            state["judge_calls"].append((pair.pair_id, pair.attempt, list(warning_flags)))
            return state["votes_by_key"].get(
                (pair.pair_id, pair.attempt), [_pass_vote(r) for r in settings.judge_roles]
            )

    class Translator:
        def __init__(self, runs: RunStore) -> None:
            self._runs = runs

        async def repair(self, requests):
            return [self._repair_pair(request) for request in requests]

        def _repair_pair(self, request):
            run_id, batch_id = request.run_id, request.batch_id
            pair_id, feedback = request.pair_ids[0], request.repair_feedback
            state["repair_calls"].append((run_id, batch_id, pair_id, feedback))
            if state["repair_error"] is not None:
                raise state["repair_error"]
            repaired = _make_pair(
                pair_id,
                run_id=run_id,
                batch_id=batch_id,
                attempt=2,
                answer_vi="Đốm lá đỏ đã sửa",
                repair_feedback=feedback,
            )
            with self._runs.open_artifact(run_id, "translation") as artifact:
                RunStore.append(artifact, repaired)
            return repaired

    def build_service(
        *,
        custom_settings: ValidationSettings | None = None,
        custom_rules: TranslationRuleSettings | None = None,
        custom_glossary: GlossarySettings | None = None,
    ) -> ValidationService:
        runs = RunStore(runs_dir, custom_glossary or glossary)
        return ValidationService(
            settings=custom_settings or settings,
            rule_settings=custom_rules or rule_settings,
            runs=runs,
            judges=Judges(),
            translator=Translator(runs),
        )

    return runs_dir, glossary_path, settings, rule_settings, glossary, state, build_service


@contextmanager
def _client_for(service: ValidationService):
    with TestClient(app) as client:
        runtime = client.app.state.runtimes.current
        client.app.state.runtimes.current = replace(runtime, validation=service)
        yield client


def test_validate_batch_handles_blocking_warning_repair_and_resume(validation_env):
    runs_dir, _, _, _, _, state, build_service = validation_env
    pairs = [
        _make_pair("p_pass", answer_vi="Đốm lá đỏ trên lá"),
        _make_pair("p_block").model_copy(update={"answer_english": "2 red leaf spot"}),
        _make_pair("p_repair"),
    ]
    _write_translation_run(runs_dir, pairs)
    warning = PersistedRuleFlag(rule="added_label", details=("lá",), severity="warning", field="answer")
    state["votes_by_key"] = {
        ("p_repair", 1): [_fail_vote("judge_a", "Sửa tên"), _pass_vote("judge_b"), _pass_vote("judge_c")],
        ("p_repair", 2): [_pass_vote("judge_a"), _pass_vote("judge_b"), _pass_vote("judge_c")],
    }

    with _client_for(build_service()) as client:
        response = client.post(URL, json={"run_id": "run1", "batch_id": "pilot"})
        assert response.status_code == 200, response.text
        summary = response.json()
        assert summary["total_pairs"] == 3
        assert summary["counts_by_status"] == {"pass": 2, "pending": 1}
        assert [(v["pair_id"], v["attempt"], v["status"]) for v in summary["verdicts"]] == [
            ("p_pass", 1, "pass"),
            ("p_block", 1, "pending"),
            ("p_repair", 1, "repair"),
            ("p_repair", 2, "pass"),
        ]
        # Blocking pair skipped judges; warning pair passed warnings to judges.
        assert [(pid, att) for pid, att, _ in state["judge_calls"]] == [
            ("p_pass", 1),
            ("p_repair", 1),
            ("p_repair", 2),
        ]
        assert state["judge_calls"][0][2] == [warning]
        blocked_verdict = summary["verdicts"][1]
        assert blocked_verdict["judges_skipped"] is True
        assert blocked_verdict["judge_votes"] == []
        assert len(state["repair_calls"]) == 1

        # Second call resumes without re-running rules, judges, or repair.
        state["judge_calls"].clear()
        state["repair_calls"].clear()
        with patch("src.validation.service.check_pair") as check_rules:
            resumed = client.post(URL, json={"run_id": "run1", "batch_id": "pilot"})
            check_rules.assert_not_called()
        assert resumed.status_code == 200
        assert resumed.json() == summary
        assert state["judge_calls"] == []
        assert state["repair_calls"] == []


def test_validate_auto_repair_false_skips_repair_but_uses_existing_attempt_two(validation_env):
    runs_dir, _, _, _, _, state, build_service = validation_env
    _write_translation_run(
        runs_dir,
        [
            _make_pair("p_wait"),
            _make_pair("p_done"),
            _make_pair("p_done", attempt=2, answer_vi="Đốm lá đỏ sửa sẵn", repair_feedback="Fix"),
        ],
    )
    state["votes_by_key"] = {
        ("p_wait", 1): [_fail_vote("judge_a", "Sửa"), _pass_vote("judge_b"), _pass_vote("judge_c")],
        ("p_done", 1): [_fail_vote("judge_a", "Fix"), _pass_vote("judge_b"), _pass_vote("judge_c")],
        ("p_done", 2): [_fail_vote("judge_a", "Still bad"), _pass_vote("judge_b"), _pass_vote("judge_c")],
    }

    with _client_for(build_service()) as client:
        response = client.post(URL, json={"run_id": "run1", "batch_id": "pilot", "auto_repair": False})
        assert response.status_code == 200, response.text
        summary = response.json()
        assert summary["counts_by_status"] == {"repair": 1, "pending": 1}
        assert state["repair_calls"] == []


def test_validate_rejects_policy_mismatch_and_missing_policy(validation_env):
    runs_dir, glossary_path, settings, rule_settings, glossary, _, build_service = validation_env
    run_dir = _write_translation_run(runs_dir, [_make_pair("p1")])

    with _client_for(build_service()) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 200

    # Changing policy_version conflicts.
    changed_settings = settings.model_copy(update={"policy_version": "val-v2"})
    with _client_for(build_service(custom_settings=changed_settings)) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 409

    # Changing rules conflicts.
    changed_rules = TranslationRuleSettings(english_words=frozenset({"leaf"}))
    with _client_for(build_service(custom_rules=changed_rules)) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 409

    # Changing glossary content conflicts.
    glossary_path.write_text("source,target\ntea,trà\n", encoding="utf-8")
    with _client_for(build_service(custom_glossary=glossary)) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 409

    # Missing policy when verdicts already exist conflicts.
    (run_dir / "validation-policy.json").unlink()
    with _client_for(build_service()) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 409


def test_validate_rejects_locked_run_and_corrupt_artifacts(validation_env):
    runs_dir, _, _, _, _, _, build_service = validation_env
    run_dir = _write_translation_run(runs_dir, [_make_pair("p1")])

    with (run_dir / "validations.jsonl").open("a+", encoding="utf-8") as locked:
        fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with _client_for(build_service()) as client:
            assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 409

    # Missing trailing newline in saved verdict artifact.
    with _client_for(build_service()) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 200
    artifact = run_dir / "validations.jsonl"
    artifact.write_text(artifact.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
    with _client_for(build_service()) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 409


def test_validate_rejects_locked_translation_and_recovers_after_release(validation_env):
    runs_dir, _, _, _, _, state, build_service = validation_env
    run_dir = _write_translation_run(runs_dir, [_make_pair("p1")])

    with (run_dir / "translations.jsonl").open("a+", encoding="utf-8") as locked:
        fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with _client_for(build_service()) as client:
            response = client.post(URL, json={"run_id": "run1", "batch_id": "pilot"})
            assert response.status_code == 409
            assert response.json()["detail"] == "Translation is already running for this run"
            assert state["judge_calls"] == []
            # A refused request can leave an empty validations.jsonl; no verdict may be saved.
            artifact = run_dir / "validations.jsonl"
            assert not artifact.exists() or artifact.read_text(encoding="utf-8") == ""
            assert not (run_dir / "validation-policy.json").exists()

    with _client_for(build_service()) as client:
        response = client.post(URL, json={"run_id": "run1", "batch_id": "pilot"})
        assert response.status_code == 200, response.text


def test_validate_rejects_locked_translation_before_the_policy_exists(validation_env):
    runs_dir, _, _, _, _, _, build_service = validation_env
    run_dir = runs_dir / "run1"
    run_dir.mkdir(parents=True)

    with (run_dir / "translations.jsonl").open("a+", encoding="utf-8") as locked:
        fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with _client_for(build_service()) as client:
            response = client.post(URL, json={"run_id": "run1", "batch_id": "pilot"})
            assert response.status_code == 409
            assert response.json()["detail"] == "Translation is already running for this run"


def test_validate_rejects_a_second_validation_during_a_repair(validation_env):
    """Both write locks are held, the state while a validation repairs a pair."""
    runs_dir, _, _, _, _, _, build_service = validation_env
    run_dir = _write_translation_run(runs_dir, [_make_pair("p1")])

    with (run_dir / "validations.jsonl").open("a+", encoding="utf-8") as validation_lock:
        fcntl.flock(validation_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with (run_dir / "translations.jsonl").open("a+", encoding="utf-8") as translation_lock:
            fcntl.flock(translation_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with _client_for(build_service()) as client:
                response = client.post(URL, json={"run_id": "run1", "batch_id": "pilot"})
                assert response.status_code == 409
                assert response.json()["detail"] == "Validation is already running for this run"


def test_validate_recovers_when_the_policy_write_stops_midway(validation_env):
    runs_dir, _, _, _, _, _, build_service = validation_env
    run_dir = _write_translation_run(runs_dir, [_make_pair("p1")])
    policy_path = run_dir / "validation-policy.json"

    with _client_for(build_service()) as client:
        with interrupt_policy_write(run_dir, "validation"):
            with pytest.raises(OSError):
                client.post(URL, json={"run_id": "run1", "batch_id": "pilot"})
        assert not policy_path.exists()

        response = client.post(URL, json={"run_id": "run1", "batch_id": "pilot"})
        assert response.status_code == 200, response.text
        assert json.loads(policy_path.read_text(encoding="utf-8"))["policy_version"] == "val-v1"


def test_validate_rejects_changed_translation_against_saved_verdict(validation_env):
    runs_dir, _, _, _, _, _, build_service = validation_env
    _write_translation_run(runs_dir, [_make_pair("p1")])
    with _client_for(build_service()) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 200

    _write_translation_run(runs_dir, [_make_pair("p1", answer_vi="Bản dịch khác")])
    with _client_for(build_service()) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 409


def test_validate_rejects_translation_artifact_with_mismatched_run_id(validation_env):
    runs_dir, _, _, _, _, _, build_service = validation_env
    _write_translation_run(runs_dir, [_make_pair("p1", run_id="other-run")], run_id="run1")
    with _client_for(build_service()) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 409


def test_validate_maps_errors_and_missing_inputs(validation_env):
    runs_dir, _, _, _, _, state, build_service = validation_env

    # Missing translations.jsonl -> 409
    with _client_for(build_service()) as client:
        response = client.post(URL, json={"run_id": "run_missing", "batch_id": "pilot"})
        assert response.status_code == 409
        assert response.json()["detail"] == "Missing translation artifact or policy for this run"
    assert not (runs_dir / "run_missing").exists()

    _write_translation_run(runs_dir, [_make_pair("p1")])
    # Empty / unknown batch or pair_ids -> 422
    with _client_for(build_service()) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "other"}).status_code == 422
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot", "pair_ids": ["nope"]}).status_code == 422

    # Repair API error -> 502
    state["votes_by_key"] = {
        ("p1", 1): [_fail_vote("judge_a", "Sửa"), _pass_vote("judge_b"), _pass_vote("judge_c")],
    }
    state["repair_error"] = UnexpectedModelBehavior("No reply")
    with _client_for(build_service()) as client:
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 502


def test_unconfigured_validation_returns_503():
    with TestClient(app) as client:
        assert client.app.state.runtimes.current.validation is None
        assert client.post(URL, json={"run_id": "run1", "batch_id": "pilot"}).status_code == 503


def test_lifespan_rejects_same_model_as_translation_when_disallowed(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    monkeypatch.setattr(app_config.pipeline, "config_path", config)
    monkeypatch.setattr(app_config.pipeline, "data_dir", tmp_path)
    (tmp_path / "glossary.csv").write_text("source,target\ntea,chè\n", encoding="utf-8")
    config.write_text(
        yaml.safe_dump(
            {
                "glossary": {"path": "glossary.csv", "version": "v1"},
                "translation": {
                    "source": str(tmp_path / "pairs.parquet"),
                    "policy_version": "t1",
                    "prompt": "Translate.",
                },
                "translation_rules": {"english_words": ["leaf"]},
                "validation": {
                    "policy_version": "v1",
                    "judge_roles": ["judge_a"],
                    "judge_prompt": "Judge.",
                },
            }
        ),
        encoding="utf-8",
    )

    def _respond(_messages, info):
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {})])

    same_model_a = FunctionModel(_respond, model_name="gpt-same")
    same_model_b = FunctionModel(_respond, model_name="gpt-same")

    monkeypatch.setattr(
        "src.pipeline.runtime.build_models",
        lambda *_: {
            "translation": same_model_a,
            "judge_a": same_model_b,
        },
    )

    with pytest.raises(ValueError, match="same model"):
        with TestClient(app):
            pass
