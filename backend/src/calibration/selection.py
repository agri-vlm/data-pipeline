"""Pure pass rules: the metrics of one run, the choice of the candidate and the final test."""

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any

from src.calibration.metrics import GradedOutcome, bootstrap_difference, calculate_outcome_metrics
from src.calibration.schema import CalibrationThresholds
from src.statistics import Rate

# 90% two-sided gives one-sided 95% bounds.
_BOOTSTRAP_CONFIDENCE = 0.90


def measure(outcomes: Sequence[GradedOutcome], human: int, cost: float, latency_seconds: float) -> dict[str, Any]:
    """Summarize the graded outcomes of one run as JSON values."""
    metrics = calculate_outcome_metrics(outcomes)
    pairs = len(outcomes)
    return {
        "pairs": pairs,
        **asdict(metrics),
        "translation_errors": asdict(Rate(sum(outcome.first_has_error for outcome in outcomes), pairs)),
        "human": asdict(Rate(human, pairs)),
        "recall_bound": metrics.recall.calculate_bound("lower"),
        "missed_bound": metrics.missed_errors.calculate_bound("upper"),
        "cost_per_pair": cost / pairs if pairs else None,
        "latency_per_pair": latency_seconds / pairs if pairs else None,
    }


def check_thresholds(row: Mapping[str, Any], thresholds: CalibrationThresholds) -> list[str]:
    """Return the recall floor and missed error ceiling failures of one run.

    A rate without data has the widest bound, so it passes only a threshold that asks for nothing.
    """
    recall = row["recall_bound"] if row["recall_bound"] is not None else 0.0
    missed = row["missed_bound"] if row["missed_bound"] is not None else 1.0
    failures = []
    if recall < thresholds.recall_floor:
        failures.append(f"recall lower bound {recall:.3f} is below {thresholds.recall_floor}")
    if missed > thresholds.missed_error_ceiling:
        failures.append(f"missed error upper bound {missed:.3f} is above {thresholds.missed_error_ceiling}")
    return failures


def choose_candidate(rows: list[dict[str, Any]], thresholds: CalibrationThresholds) -> dict[str, Any] | None:
    """Select the cheapest row that passes, and record in each row why it won or lost.

    The baseline is measured but cannot be selected. A row with a `rejection` cannot be selected.

    Returns:
        The winning row, or None.
    """
    passing = []
    for row in rows:
        if row["is_baseline"]:
            row["reason"] = "baseline, not a candidate"
            continue
        if row.get("rejection"):
            row["reason"] = f"rejected: {row['rejection']}"
            continue
        failures = check_thresholds(row, thresholds)
        share = row["human"]["numerator"] / row["pairs"]
        if share > thresholds.human_share_ceiling:
            failures.append(f"HUMAN share {share:.3f} is above {thresholds.human_share_ceiling}")
        if failures:
            row["reason"] = f"rejected: {'; '.join(failures)}"
        else:
            passing.append(row)
    if not passing:
        return None
    winner = min(passing, key=lambda row: (row["cost_per_pair"], -(row["recall_bound"] or 0), row["name"]))
    winner["reason"] = (
        f"selected: cheapest of {len(passing)} passing, {winner['cost_per_pair']:.6f} USD for each pair, "
        f"recall lower bound {_format(winner['recall_bound'])}, "
        f"missed error upper bound {_format(winner['missed_bound'])}"
    )
    for row in passing:
        if row is not winner:
            row["reason"] = (
                f"passed, but costs more: {row['cost_per_pair']:.6f} against {winner['cost_per_pair']:.6f} USD"
            )
    return winner


def check_final(
    candidate: Sequence[GradedOutcome],
    baseline: Sequence[GradedOutcome],
    row: Mapping[str, Any],
    thresholds: CalibrationThresholds,
    *,
    resamples: int,
    seed: int,
) -> tuple[dict[str, Any], list[str]]:
    """Apply the held-out rules: the thresholds and the paired bootstrap margins against the baseline.

    Returns:
        The differences as JSON values, and the failed rules.
    """
    failures = check_thresholds(row, thresholds)
    differences = {
        metric: asdict(
            bootstrap_difference(
                candidate, baseline, metric, resamples=resamples, seed=seed, confidence=_BOOTSTRAP_CONFIDENCE
            )
        )
        for metric in ("recall", "missed_errors")
    }
    # A difference without data spans every value, as a rate without data does.
    lower = differences["recall"]["lower"]
    lower = -1.0 if lower is None else lower
    upper = differences["missed_errors"]["upper"]
    upper = 1.0 if upper is None else upper
    if lower < -thresholds.recall_margin:
        failures.append(f"recall change can be {lower:.3f}, below -{thresholds.recall_margin}")
    if upper > thresholds.missed_error_margin:
        failures.append(f"missed error change can be {upper:.3f}, above {thresholds.missed_error_margin}")
    return differences, failures


def _format(value: float | None) -> str:
    return "not measured" if value is None else f"{value:.3f}"
