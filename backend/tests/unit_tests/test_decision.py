"""Unit tests for the pure validation routing policy `decide()`."""

import pytest

from src.validation.decision import Decision, decide
from src.validation.schema import JudgeVote, PersistedRuleFlag, VerdictRoute, VerdictStatus


def _pass(role: str) -> JudgeVote:
    return JudgeVote(role=role, model="openai:m", status="valid", vote="pass", reason="Accurate")


def _fail(role: str, reason: str, correction: str | None = None) -> JudgeVote:
    return JudgeVote(role=role, model="openai:m", status="valid", vote="fail", reason=reason, correction=correction)


@pytest.mark.parametrize(
    ("expected_judges", "min_pass_votes"),
    [
        (0, None),
        (-1, None),
        (2, 0),
        (2, 3),
    ],
)
def test_decide_rejects_invalid_thresholds(expected_judges, min_pass_votes):
    with pytest.raises(ValueError):
        decide(1, [], [], expected_judges=expected_judges, min_pass_votes=min_pass_votes)


def test_blocking_rule_flag_takes_priority_over_passing_votes():
    blocking = PersistedRuleFlag(rule="number_mismatch", details=("missing 2",), severity="blocking")
    result = decide(1, [blocking], [_pass("a"), _pass("b"), _pass("c")], expected_judges=3)
    assert result == Decision(VerdictRoute.HUMAN, VerdictStatus.PENDING, None)


def test_warning_rule_flag_does_not_block_passing_votes():
    warning = PersistedRuleFlag(rule="added_label", details=("lá",), severity="warning")
    result = decide(1, [warning], [_pass("a"), _pass("b"), _pass("c")], expected_judges=3)
    assert result == Decision(VerdictRoute.PASS, VerdictStatus.PASS, None)


@pytest.mark.parametrize(
    "votes",
    [
        [_pass("a"), _pass("b")],
        [_pass("a"), _pass("b"), JudgeVote(role="c", model="openai:m", status="invalid", error="Bad JSON")],
        [_pass("a"), _pass("b"), JudgeVote(role="c", model="openai:m", status="error", error="Timeout")],
    ],
)
def test_missing_invalid_or_error_vote_routes_to_human(votes):
    assert decide(1, [], votes, expected_judges=3) == Decision(VerdictRoute.HUMAN, VerdictStatus.PENDING, None)


def test_min_pass_votes_allows_configured_majority():
    votes = [_pass("a"), _pass("b"), _fail("c", "Minor style issue")]
    assert decide(1, [], votes, expected_judges=3) == Decision(VerdictRoute.HUMAN, VerdictStatus.PENDING, None)
    assert decide(1, [], votes, expected_judges=3, min_pass_votes=2) == Decision(
        VerdictRoute.PASS, VerdictStatus.PASS, None
    )


def test_attempt_one_all_fails_with_corrections_routes_to_repair_deterministically():
    votes = [
        _fail("judge_a", "Wrong crop name", "Use cây chè"),
        _pass("judge_b"),
        _fail("judge_c", "Missing number", "Keep 2 tuần"),
    ]
    result = decide(1, [], votes, expected_judges=3)
    assert result.route is VerdictRoute.REPAIR
    assert result.status is VerdictStatus.REPAIR
    assert result.feedback is not None
    assert "judge_a" in result.feedback
    assert "Wrong crop name" in result.feedback
    assert "Use cây chè" in result.feedback
    assert "judge_c" in result.feedback
    assert "Missing number" in result.feedback
    assert "Keep 2 tuần" in result.feedback
    assert result.feedback.index("judge_a") < result.feedback.index("judge_c")
    assert "judge_b" not in result.feedback


def test_attempt_one_fail_without_correction_routes_to_human():
    votes = [
        _fail("judge_a", "Wrong crop name", "Use cây chè"),
        _fail("judge_b", "Ambiguous wording", None),
        _pass("judge_c"),
    ]
    assert decide(1, [], votes, expected_judges=3) == Decision(VerdictRoute.HUMAN, VerdictStatus.PENDING, None)


def test_attempt_two_non_pass_routes_to_human_even_with_corrections():
    votes = [
        _fail("judge_a", "Still wrong", "Fix again"),
        _pass("judge_b"),
        _pass("judge_c"),
    ]
    assert decide(2, [], votes, expected_judges=3) == Decision(VerdictRoute.HUMAN, VerdictStatus.PENDING, None)
