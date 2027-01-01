"""Shared statistical rates, agreement and finite-population bounds."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from math import sqrt
from statistics import NormalDist
from typing import Literal


@dataclass(frozen=True)
class Rate:
    """A proportion that keeps its counts, so that a bound stays computable."""

    numerator: int
    denominator: int

    @property
    def value(self) -> float | None:
        """The proportion, or None when the denominator is 0."""
        return self.numerator / self.denominator if self.denominator else None

    def calculate_bound(self, side: Literal["lower", "upper"], confidence: float = 0.95) -> float | None:
        """Calculate a one-sided Wilson score bound.

        Wilson stays informative at 0 errors, where a bootstrap interval collapses to a point.

        Args:
            side: Which bound to return.
            confidence: One-sided confidence level.

        Returns:
            The bound, or None when the denominator is 0.
        """
        if not self.denominator:
            return None
        z = NormalDist().inv_cdf(confidence)
        trials = self.denominator
        proportion = self.numerator / trials
        center = proportion + z**2 / (2 * trials)
        margin = z * sqrt(proportion * (1 - proportion) / trials + z**2 / (4 * trials**2))
        signed_margin = margin if side == "upper" else -margin
        return (center + signed_margin) / (1 + z**2 / trials)


@dataclass(frozen=True)
class Agreement:
    """How much a panel of raters agrees."""

    raw_agreement: float
    kappa: float | None


def calculate_agreement(votes: Sequence[Sequence[bool]]) -> Agreement:
    """Calculate the mean raw agreement and Fleiss' kappa of pass/fail votes.

    Args:
        votes: The votes of each item. Every item has the same number of raters, at least two.

    Returns:
        The agreement. Kappa is None when every vote is the same, because it is undefined there.

    Raises:
        ValueError: There are no items, or the rater counts differ or are below two.
    """
    rater_counts = {len(item) for item in votes}
    if len(rater_counts) != 1 or min(rater_counts) < 2:
        raise ValueError("Every item needs the same number of votes, at least two")
    raters = rater_counts.pop()
    pass_counts = [sum(item) for item in votes]
    agreeing_pairs = sum(count * (count - 1) + (raters - count) * (raters - count - 1) for count in pass_counts)
    raw_agreement = agreeing_pairs / (len(votes) * raters * (raters - 1))
    true_share = sum(pass_counts) / (len(votes) * raters)
    if true_share in (0.0, 1.0):
        return Agreement(raw_agreement, None)
    chance = true_share**2 + (1 - true_share) ** 2
    return Agreement(raw_agreement, (raw_agreement - chance) / (1 - chance))


def calculate_hypergeometric_bound(errors: int, sample_size: int, population_size: int, confidence: float) -> float:
    """Calculate the one-sided upper bound of the error rate of a finite population.

    The bound follows from a simple random sample without replacement. It is K / population_size
    for the largest K where the probability of observing at most `errors` errors stays above
    1 - confidence. A full census gives the exact rate.

    Args:
        errors: The errors observed in the sample.
        sample_size: The number of drawn items.
        population_size: The total number of items.
        confidence: One-sided confidence level.

    Returns:
        The upper bound of the error rate.

    Raises:
        ValueError: The counts are inconsistent or the confidence is outside (0, 1).
    """
    if not 0 <= errors <= sample_size <= population_size or sample_size < 1 or not 0 < confidence < 1:
        raise ValueError("Need 0 <= errors <= sample_size <= population_size, sample_size >= 1, 0 < confidence < 1")
    if sample_size == population_size:
        return errors / population_size

    total = math.comb(population_size, sample_size)
    threshold = 1 - confidence

    def probability_at_most(population_errors: int) -> float:
        """P(X <= errors) when the population holds `population_errors` errors."""
        cumulative = 0
        for observed in range(errors + 1):
            if observed <= population_errors and sample_size - observed <= population_size - population_errors:
                cumulative += math.comb(population_errors, observed) * math.comb(
                    population_size - population_errors, sample_size - observed
                )
        return cumulative / total

    # The probability falls as K grows, so binary search finds the largest K above the threshold.
    low = errors
    high = population_size - (sample_size - errors)
    while low < high:
        middle = (low + high + 1) // 2
        if probability_at_most(middle) > threshold:
            low = middle
        else:
            high = middle - 1
    return low / population_size
