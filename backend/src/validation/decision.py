"""Pure routing policy (step 4.5 / 6): combines rule flags and judge votes into PASS, REPAIR, or HUMAN."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from src.validation.schema import JudgeVote, PersistedRuleFlag, VerdictRoute, VerdictStatus


@dataclass(frozen=True, slots=True)
class Decision:
    """Routing outcome produced by `decide()` for one pair attempt."""

    route: VerdictRoute
    status: VerdictStatus
    feedback: str | None = None


def decide(
    attempt: Literal[1, 2],
    rule_flags: Sequence[PersistedRuleFlag],
    judge_votes: Sequence[JudgeVote],
    *,
    expected_judges: int,
    min_pass_votes: int | None = None,
) -> Decision:
    """Apply the ordered validation routing rules to one pair's signals."""
    if expected_judges < 1:
        raise ValueError("expected_judges must be at least 1")
    required_passes = expected_judges if min_pass_votes is None else min_pass_votes
    if not 1 <= required_passes <= expected_judges:
        raise ValueError("min_pass_votes must be between 1 and expected_judges")

    if any(flag.severity == "blocking" for flag in rule_flags):
        return Decision(VerdictRoute.HUMAN, VerdictStatus.PENDING)

    valid_votes = [vote for vote in judge_votes if vote.status == "valid"]
    if len(valid_votes) < expected_judges:
        return Decision(VerdictRoute.HUMAN, VerdictStatus.PENDING)

    if sum(vote.vote == "pass" for vote in valid_votes) >= required_passes:
        return Decision(VerdictRoute.PASS, VerdictStatus.PASS)

    fail_votes = [vote for vote in valid_votes if vote.vote == "fail"]
    if attempt == 1 and fail_votes and all(vote.correction for vote in fail_votes):
        feedback = "\n".join(
            f"- [{vote.role}] Reason: {vote.reason}; Correction: {vote.correction}" for vote in fail_votes
        )
        return Decision(VerdictRoute.REPAIR, VerdictStatus.REPAIR, feedback)

    return Decision(VerdictRoute.HUMAN, VerdictStatus.PENDING)
