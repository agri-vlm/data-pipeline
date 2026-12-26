"""Unit tests for validation DTOs, settings and persisted verdict invariants."""

import pytest
from pydantic import ValidationError

from src.validation.rules import RuleField, RuleFlag, TranslationRule
from src.validation.schema import (
    JudgeVote,
    PairVerdict,
    PersistedRuleFlag,
    ValidationRequest,
    ValidationSettings,
    ValidationSummary,
    VerdictRoute,
    VerdictStatus,
)


def _base_pair() -> dict[str, object]:
    return {
        "run_id": "run1",
        "batch_id": "pilot",
        "pair_id": "p1",
        "image_id": "img1",
        "image_reference": "img1",
        "group_id": "g1",
        "split": "validation",
        "question_type": "diagnosis",
        "question_english": "What disease is this?",
        "answer_english": "Red leaf spot",
        "question_vietnamese": "Đây là bệnh gì?",
        "answer_vietnamese": "Đốm lá đỏ",
        "labels": {"crop": "tea", "disease": "red leaf spot", "category": "disease", "severity": "UNKNOWN"},
        "attempt": 1,
    }


def _valid_vote(role: str = "judge_a", vote: str = "pass", correction: str | None = None) -> dict[str, object]:
    return {
        "role": role,
        "model": "openai:gpt-test",
        "status": "valid",
        "vote": vote,
        "reason": "Looks accurate",
        "correction": correction,
    }


def test_judge_vote_accepts_valid_and_failure_shapes():
    passed = JudgeVote.model_validate(_valid_vote())
    failed = JudgeVote.model_validate(_valid_vote(vote="fail", correction="Sửa thành lá chè"))
    invalid = JudgeVote(role="judge_a", model="openai:gpt-test", status="invalid", error="Bad JSON")
    errored = JudgeVote(role="judge_b", model="openai:gpt-test", status="error", error="Timeout")

    assert passed.vote == "pass"
    assert failed.correction == "Sửa thành lá chè"
    assert invalid.vote is None
    assert errored.error == "Timeout"


@pytest.mark.parametrize(
    "payload",
    [
        {"role": "j", "model": "m", "status": "valid", "reason": "ok"},
        {"role": "j", "model": "m", "status": "valid", "vote": "pass"},
        {"role": "j", "model": "m", "status": "valid", "vote": "pass", "reason": "ok", "error": "oops"},
        {"role": "j", "model": "m", "status": "invalid"},
        {"role": "j", "model": "m", "status": "error", "vote": "fail", "error": "boom"},
        {"role": "j", "model": "m", "status": "valid", "vote": "pass", "reason": "ok", "extra": 1},
    ],
)
def test_judge_vote_rejects_inconsistent_fields(payload):
    with pytest.raises(ValidationError):
        JudgeVote.model_validate(payload)


def test_persisted_rule_flag_defaults_and_converts_rule_flag():
    flag = PersistedRuleFlag(rule="number_mismatch", details=("missing 2",))
    assert flag.severity == "blocking"
    assert flag.field == "pair"

    rule = RuleFlag(TranslationRule.LEFTOVER_ENGLISH, ("spot",), field=RuleField.ANSWER)
    converted = PersistedRuleFlag.model_validate(rule, from_attributes=True)
    assert converted.rule == "leftover_english"
    assert converted.details == ("spot",)
    assert converted.severity == "blocking"
    assert converted.field == "answer"


def test_pair_verdict_forbids_votes_when_judges_skipped():
    verdict = PairVerdict.model_validate(
        {
            **_base_pair(),
            "policy_version": "v1",
            "rule_flags": [{"rule": "number_mismatch", "details": ["missing 1"]}],
            "judges_skipped": True,
            "judge_votes": [],
            "route": VerdictRoute.HUMAN,
            "status": VerdictStatus.PENDING,
        }
    )
    assert verdict.judges_skipped is True
    assert verdict.judge_votes == []

    with pytest.raises(ValidationError):
        PairVerdict.model_validate(
            {
                **_base_pair(),
                "policy_version": "v1",
                "rule_flags": [{"rule": "number_mismatch", "details": ["missing 1"]}],
                "judges_skipped": True,
                "judge_votes": [_valid_vote()],
                "route": VerdictRoute.HUMAN,
                "status": VerdictStatus.PENDING,
            }
        )


def test_pair_verdict_rejects_attempt_above_two():
    with pytest.raises(ValidationError):
        PairVerdict.model_validate(
            {
                **_base_pair(),
                "attempt": 3,
                "policy_version": "v1",
                "rule_flags": [],
                "judges_skipped": False,
                "judge_votes": [],
                "route": VerdictRoute.HUMAN,
                "status": VerdictStatus.PENDING,
            }
        )


def test_validation_settings_checks_roles_and_min_pass_votes():
    settings = ValidationSettings(
        policy_version="v1",
        judge_roles=("judge_a", "judge_b", "judge_c"),
        judge_prompt="Judge.",
    )
    assert settings.min_pass_votes is None
    assert settings.allow_same_model_as_translation is False
    assert settings.images_root is None

    with pytest.raises(ValidationError):
        ValidationSettings(policy_version="v1", judge_roles=("judge_a", "judge_a"), judge_prompt="Judge.")
    with pytest.raises(ValidationError):
        ValidationSettings(
            policy_version="v1",
            judge_roles=("judge_a", "judge_b"),
            judge_prompt="Judge.",
            min_pass_votes=3,
        )
    with pytest.raises(ValidationError):
        ValidationSettings(
            policy_version="v1",
            judge_roles=("judge_a",),
            judge_prompt="Judge.",
            min_pass_votes=0,
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"run_id": "../escape", "batch_id": "b1"},
        {"run_id": "run1", "batch_id": "b1", "pair_ids": []},
        {"run_id": "run1", "batch_id": "b1", "pair_ids": ["a", "a"]},
        {"run_id": "run1", "batch_id": "b1", "unknown": True},
    ],
)
def test_validation_request_rejects_invalid_input(payload):
    with pytest.raises(ValidationError):
        ValidationRequest.model_validate(payload)


def test_validation_request_defaults_and_summary_shape():
    request = ValidationRequest(run_id="run_1", batch_id="pilot")
    assert request.pair_ids is None
    assert request.auto_repair is True

    summary = ValidationSummary(
        run_id="run_1",
        batch_id="pilot",
        total_pairs=0,
        counts_by_status={},
        verdicts=[],
    )
    assert summary.total_pairs == 0
