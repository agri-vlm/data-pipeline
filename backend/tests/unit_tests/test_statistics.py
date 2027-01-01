"""Tests for the hypergeometric bound of the blind audit (src/statistics.py)."""

from fractions import Fraction
from math import comb

import pytest

from src.statistics import calculate_hypergeometric_bound

CONFIDENCE = 0.95


@pytest.mark.parametrize(
    ("sample_size", "population_size", "ceiling", "max_errors"),
    [
        (300, 5000, 0.03, 4),
        (200, 200, 0.05, 10),
        (200, 201, 0.05, 9),
        (200, 1000, 0.05, 5),
        (200, 5000, 0.05, 4),
        (200, 10000, 0.05, 4),
    ],
)
def test_known_boundaries_hold_on_both_sides(sample_size, population_size, ceiling, max_errors):
    """The contract fixes the largest error count whose bound stays within the ceiling."""
    assert calculate_hypergeometric_bound(max_errors, sample_size, population_size, CONFIDENCE) <= ceiling
    assert calculate_hypergeometric_bound(max_errors + 1, sample_size, population_size, CONFIDENCE) > ceiling


@pytest.mark.parametrize("errors", [0, 1, 10, 200])
def test_full_census_gives_the_exact_rate(errors):
    bound = calculate_hypergeometric_bound(errors, 200, 200, CONFIDENCE)

    assert bound == pytest.approx(errors / 200, rel=1e-12)


def test_census_with_only_errors_bounds_the_whole_population():
    assert calculate_hypergeometric_bound(5, 5, 5, CONFIDENCE) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("errors", "sample_size", "population_size", "confidence"),
    [
        (-1, 10, 100, 0.95),
        (11, 10, 100, 0.95),
        (5, 10, 9, 0.95),
        (0, 0, 100, 0.95),
        (0, 0, 0, 0.95),
        (0, 10, 100, 0.0),
        (0, 10, 100, 1.0),
        (0, 10, 100, -0.5),
        (0, 10, 100, 1.5),
    ],
)
def test_invalid_input_raises_value_error(errors, sample_size, population_size, confidence):
    with pytest.raises(ValueError):
        calculate_hypergeometric_bound(errors, sample_size, population_size, confidence)


def brute_force_bound(errors: int, sample_size: int, population_size: int, confidence: float) -> float:
    """Reference: scan every K and keep the largest with P(X <= errors | K) > 1 - confidence."""
    threshold = Fraction(1 - confidence)
    best = None
    for errors_in_population in range(errors, population_size - (sample_size - errors) + 1):
        favorable = sum(
            comb(errors_in_population, drawn) * comb(population_size - errors_in_population, sample_size - drawn)
            for drawn in range(0, min(errors, errors_in_population) + 1)
            if 0 <= sample_size - drawn <= population_size - errors_in_population
        )
        if Fraction(favorable, comb(population_size, sample_size)) > threshold:
            best = errors_in_population
    assert best is not None
    return best / population_size


@pytest.mark.parametrize(
    ("errors", "sample_size", "population_size", "confidence"),
    [
        (1, 5, 20, 0.95),
        (0, 3, 10, 0.9),
        (2, 4, 8, 0.95),
        (3, 5, 5, 0.95),
        (1, 4, 6, 0.95),
    ],
)
def test_bound_matches_a_brute_force_scan_on_small_populations(errors, sample_size, population_size, confidence):
    bound = calculate_hypergeometric_bound(errors, sample_size, population_size, confidence)

    assert bound == pytest.approx(brute_force_bound(errors, sample_size, population_size, confidence), rel=1e-12)
