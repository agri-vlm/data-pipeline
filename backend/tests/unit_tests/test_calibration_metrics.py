import pytest

from src.calibration.metrics import (
    Difference,
    GradedOutcome,
    bootstrap_difference,
    calculate_judge_metrics,
    calculate_outcome_metrics,
)
from src.statistics import Rate, calculate_agreement


def make_outcome(
    pair_id: str,
    *,
    first_has_error: bool = False,
    first_passed: bool = True,
    repaired: bool = False,
    final_passed: bool = True,
    final_has_error: bool = False,
    group_id: str | None = None,
) -> GradedOutcome:
    return GradedOutcome(
        pair_id=pair_id,
        group_id=group_id or f"group-{pair_id}",
        first_has_error=first_has_error,
        first_passed=first_passed,
        repaired=repaired,
        final_passed=final_passed,
        final_has_error=final_has_error,
    )


def test_outcome_metrics_follow_the_spec_definitions():
    outcomes = [
        make_outcome("clean"),
        make_outcome("missed", first_has_error=True, final_has_error=True),
        make_outcome("fixed", first_has_error=True, first_passed=False, repaired=True),
        make_outcome(
            "still-bad",
            first_has_error=True,
            first_passed=False,
            repaired=True,
            final_passed=False,
            final_has_error=True,
        ),
        make_outcome("false-alarm", first_passed=False, final_passed=False),
    ]

    metrics = calculate_outcome_metrics(outcomes)

    assert metrics.recall == Rate(2, 3)
    assert metrics.precision == Rate(2, 3)
    assert metrics.missed_errors == Rate(1, 3)
    assert metrics.repair_success == Rate(1, 2)


def test_outcome_metrics_without_errors_have_no_recall():
    metrics = calculate_outcome_metrics([make_outcome("a"), make_outcome("b")])

    assert metrics.recall == Rate(0, 0)
    assert metrics.precision == Rate(0, 0)
    assert metrics.missed_errors == Rate(0, 2)
    assert metrics.repair_success == Rate(0, 0)


def test_agreement_is_low_when_errors_are_rare():
    votes = [[True, True, True]] * 48 + [[True, True, False]] * 2

    agreement = calculate_agreement(votes)

    assert agreement.raw_agreement == pytest.approx(0.9733, abs=5e-5)
    assert agreement.kappa == pytest.approx(-0.0135, abs=5e-5)


def test_agreement_has_no_kappa_when_every_vote_is_the_same():
    agreement = calculate_agreement([[True, True, True], [True, True, True]])

    assert agreement.raw_agreement == 1.0
    assert agreement.kappa is None


def test_full_agreement_on_two_verdicts_has_kappa_one():
    agreement = calculate_agreement([[True, True, True], [False, False, False]])

    assert agreement.raw_agreement == 1.0
    assert agreement.kappa == pytest.approx(1.0)


@pytest.mark.parametrize("votes", [[], [[True]], [[True, False], [True, False, True]]])
def test_agreement_needs_the_same_two_or_more_raters_on_every_item(votes):
    with pytest.raises(ValueError):
        calculate_agreement(votes)


def make_blocked_error(pair_id: str, group_id: str) -> GradedOutcome:
    return make_outcome(
        pair_id,
        group_id=group_id,
        first_has_error=True,
        first_passed=False,
        final_passed=False,
        final_has_error=True,
    )


def make_leaked_error(pair_id: str, group_id: str) -> GradedOutcome:
    return make_outcome(pair_id, group_id=group_id, first_has_error=True, final_has_error=True)


# Two leaf groups: the candidate alone blocks the error of "a", and both sides block the error of "b".
# A resample is aa (1/4, difference 1), ab (1/2, difference 0.5) or bb (1/4, difference 0).
CANDIDATE = [make_blocked_error("1", "a"), make_blocked_error("2", "b")]
BASELINE = [make_leaked_error("1", "a"), make_blocked_error("2", "b")]


@pytest.mark.parametrize(("confidence", "bounds"), [(0.95, (0.0, 1.0)), (0.4, (0.5, 0.5))])
def test_bootstrap_difference_takes_a_two_sided_percentile_interval(confidence, bounds):
    difference = bootstrap_difference(CANDIDATE, BASELINE, "recall", resamples=2000, seed=7, confidence=confidence)

    assert difference.estimate == 0.5
    assert (difference.lower, difference.upper) == bounds


def test_bootstrap_difference_keeps_the_pairs_of_a_leaf_group_together():
    candidate = [make_blocked_error("1", "a"), make_blocked_error("2", "a")]
    baseline = [make_leaked_error("1", "a"), make_blocked_error("2", "a")]

    difference = bootstrap_difference(candidate, baseline, "recall", resamples=200, seed=7)

    assert (difference.lower, difference.estimate, difference.upper) == (0.5, 0.5, 0.5)


def test_bootstrap_difference_of_missed_errors_is_candidate_minus_baseline():
    candidate = [make_outcome("1"), make_outcome("2")]
    baseline = [make_leaked_error("1", "group-1"), make_leaked_error("2", "group-2")]

    difference = bootstrap_difference(candidate, baseline, "missed_errors", resamples=200, seed=7)

    assert (difference.lower, difference.estimate, difference.upper) == (-1.0, -1.0, -1.0)


def test_bootstrap_difference_drops_resamples_without_a_denominator():
    # Only group "a" has an error, so a resample of group "b" alone has no recall.
    candidate = [make_blocked_error("1", "a"), make_outcome("2", group_id="b")]
    baseline = [make_leaked_error("1", "a"), make_outcome("2", group_id="b")]

    difference = bootstrap_difference(candidate, baseline, "recall", resamples=200, seed=7)

    assert (difference.lower, difference.estimate, difference.upper) == (1.0, 1.0, 1.0)


def test_bootstrap_difference_is_unknown_without_errors():
    outcomes = [make_outcome("1"), make_outcome("2")]

    difference = bootstrap_difference(outcomes, outcomes, "recall", resamples=50, seed=7)

    assert difference == Difference(None, None, None)


def test_bootstrap_difference_ignores_input_order():
    in_order = bootstrap_difference(CANDIDATE, BASELINE, "recall", resamples=50, seed=3, confidence=0.6)
    reversed_order = bootstrap_difference(
        CANDIDATE[::-1], BASELINE[::-1], "recall", resamples=50, seed=3, confidence=0.6
    )

    assert in_order == reversed_order


@pytest.mark.parametrize(
    "baseline",
    [
        BASELINE[:1],
        BASELINE + [make_outcome("3")],
        BASELINE + BASELINE[:1],
        [BASELINE[0], make_blocked_error("2", "other-group")],
    ],
)
def test_bootstrap_difference_rejects_sides_that_are_not_paired(baseline):
    with pytest.raises(ValueError):
        bootstrap_difference(CANDIDATE, baseline, "recall", resamples=10, seed=7)


def test_judge_metrics_compare_fail_votes_with_the_human_grade():
    # (has_error, voted_fail)
    votes = [(True, True), (True, True), (True, False), (False, True), (False, False)]

    recall, precision = calculate_judge_metrics(votes)

    assert recall == Rate(2, 3)
    assert precision == Rate(2, 3)


@pytest.mark.parametrize(
    ("rate", "side", "expected"),
    [
        (Rate(8, 10), "lower", 0.5408),
        (Rate(8, 10), "upper", 0.9314),
        # 0 errors in 149 passed pairs: the upper bound is z² / (149 + z²).
        (Rate(0, 149), "upper", 0.0178),
        (Rate(0, 149), "lower", 0.0),
    ],
)
def test_rate_bound_is_one_sided_wilson(rate, side, expected):
    assert rate.calculate_bound(side) == pytest.approx(expected, abs=5e-5)


def test_rate_without_a_denominator_has_no_value_or_bound():
    rate = Rate(0, 0)

    assert rate.value is None
    assert rate.calculate_bound("lower") is None
