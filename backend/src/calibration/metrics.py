"""Pure calibration metrics (C3): judge recall/precision against human audit labels."""

from collections.abc import Sequence
from dataclasses import dataclass
from random import Random
from typing import Literal

from src.statistics import Rate


@dataclass(frozen=True)
class GradedOutcome:
    """The result of one pair, with the human grades of its first and final translation."""

    pair_id: str
    group_id: str
    first_has_error: bool
    first_passed: bool
    repaired: bool
    final_passed: bool
    final_has_error: bool


@dataclass(frozen=True)
class OutcomeMetrics:
    """The rates of one configuration as a whole system."""

    recall: Rate
    precision: Rate
    missed_errors: Rate
    repair_success: Rate


def calculate_outcome_metrics(outcomes: Sequence[GradedOutcome]) -> OutcomeMetrics:
    """Calculate the system rates: blocking at the first attempt, leaks and repairs at the end."""
    errors = [outcome for outcome in outcomes if outcome.first_has_error]
    blocked = sum(not outcome.first_passed for outcome in outcomes)
    passed = [outcome for outcome in outcomes if outcome.final_passed]
    repaired = [outcome for outcome in outcomes if outcome.repaired]
    blocked_errors = sum(not outcome.first_passed for outcome in errors)
    return OutcomeMetrics(
        recall=Rate(blocked_errors, len(errors)),
        precision=Rate(blocked_errors, blocked),
        missed_errors=Rate(sum(outcome.final_has_error for outcome in passed), len(passed)),
        repair_success=Rate(sum(not outcome.final_has_error for outcome in repaired), len(repaired)),
    )


@dataclass(frozen=True)
class Difference:
    """A change of a rate from the baseline to the candidate, with its bootstrap interval."""

    estimate: float | None
    lower: float | None
    upper: float | None


def bootstrap_difference(
    candidate: Sequence[GradedOutcome],
    baseline: Sequence[GradedOutcome],
    metric: Literal["recall", "missed_errors"],
    *,
    resamples: int,
    seed: int,
    confidence: float = 0.95,
) -> Difference:
    """Calculate a paired bootstrap of candidate minus baseline that resamples leaf groups.

    The interval is a two-sided percentile interval, so each bound leaves (1 - confidence) / 2 outside.
    A resample where either side has a denominator of 0 has no difference, so it is dropped. The interval
    then depends on the resamples that have one. This matters when only a few groups hold the errors.

    Args:
        candidate: The graded outcomes of the candidate.
        baseline: The graded outcomes of the baseline on the same pairs.
        metric: The rate to compare.
        resamples: How many times to draw the leaf groups with replacement.
        seed: Seed of the draws.
        confidence: Two-sided confidence level.

    Returns:
        The difference. The estimate is None when a side has no denominator. The bounds are None when
        no resample has a difference.

    Raises:
        ValueError: The sides do not pair each pair ID exactly once in the same leaf group.
    """
    candidate_keys = sorted((outcome.pair_id, outcome.group_id) for outcome in candidate)
    baseline_keys = sorted((outcome.pair_id, outcome.group_id) for outcome in baseline)
    if candidate_keys != baseline_keys or len({pair_id for pair_id, _ in candidate_keys}) != len(candidate_keys):
        raise ValueError("Both sides must have the same pair IDs, each one time and in the same leaf group")
    groups: dict[str, tuple[list[GradedOutcome], list[GradedOutcome]]] = {
        group_id: ([], []) for group_id in sorted({group_id for _, group_id in candidate_keys})
    }
    for side, outcomes in enumerate((candidate, baseline)):
        for outcome in outcomes:
            groups[outcome.group_id][side].append(outcome)

    generator = Random(seed)
    group_ids = list(groups)
    differences = []
    for _ in range(resamples):
        drawn = generator.choices(group_ids, k=len(group_ids))
        difference = _subtract_rates(
            [outcome for group_id in drawn for outcome in groups[group_id][0]],
            [outcome for group_id in drawn for outcome in groups[group_id][1]],
            metric,
        )
        if difference is not None:
            differences.append(difference)

    estimate = _subtract_rates(candidate, baseline, metric)
    if not differences:
        return Difference(estimate, None, None)
    differences.sort()
    tail = (1 - confidence) / 2
    return Difference(estimate, _interpolate_quantile(differences, tail), _interpolate_quantile(differences, 1 - tail))


def _subtract_rates(
    candidate: Sequence[GradedOutcome],
    baseline: Sequence[GradedOutcome],
    metric: Literal["recall", "missed_errors"],
) -> float | None:
    candidate_value, baseline_value = (
        metrics.recall.value if metric == "recall" else metrics.missed_errors.value
        for metrics in (calculate_outcome_metrics(candidate), calculate_outcome_metrics(baseline))
    )
    if candidate_value is None or baseline_value is None:
        return None
    return candidate_value - baseline_value


def _interpolate_quantile(ordered: Sequence[float], share: float) -> float:
    position = share * (len(ordered) - 1)
    below = int(position)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (position - below) * (ordered[above] - ordered[below])


def calculate_judge_metrics(votes: Sequence[tuple[bool, bool]]) -> tuple[Rate, Rate]:
    """Calculate the recall and precision of one judge.

    Args:
        votes: One (has_error, voted_fail) entry per translation that the judge reviewed.

    Returns:
        The recall and the precision.
    """
    caught = sum(has_error and voted_fail for has_error, voted_fail in votes)
    errors = sum(has_error for has_error, _ in votes)
    fails = sum(voted_fail for _, voted_fail in votes)
    return Rate(caught, errors), Rate(caught, fails)
