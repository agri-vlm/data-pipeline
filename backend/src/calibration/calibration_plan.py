"""Evaluate one translator, judge panel and vote threshold across the selected folds."""

from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic_ai.exceptions import UnexpectedModelBehavior

from src.calibration.combination_runner import CombinationRun, CombinationRunner
from src.calibration.grading_sheet import Grade, build_item_id
from src.calibration.metrics import GradedOutcome
from src.calibration.schema import Combination
from src.calibration.selection import measure
from src.validation.schema import PairVerdict, VerdictRoute


class CalibrationPlan:
    """One candidate or baseline and the folds that contribute to its score."""

    def __init__(self, combination: Combination, min_pass_votes: int, is_baseline: bool = False) -> None:
        self.combination = combination
        self.min_pass_votes = min_pass_votes
        self.is_baseline = is_baseline
        self.folds: dict[int, CombinationRun] = {}
        self.rejection: str | None = None

    @property
    def name(self) -> str:
        return "baseline" if self.is_baseline else f"{self.combination.name}, {self.min_pass_votes} votes"

    async def run(self, runner: CombinationRunner, folds: Sequence[Sequence[str]], phase: str) -> None:
        """Discard the entire result if any fold contains an invalid translation."""
        folder = Path(phase) / ("baseline" if self.is_baseline else f"{self.combination.name}-{self.min_pass_votes}")
        try:
            for number, pair_ids in enumerate(folds, start=1):
                if pair_ids:
                    self.folds[number] = await runner.run(
                        self.combination, self.min_pass_votes, pair_ids, folder / f"fold{number}"
                    )
        except UnexpectedModelBehavior as error:
            self.folds.clear()
            self.rejection = f"invalid output of the translator: {error}"

    @property
    def attempts(self) -> Iterator[list[PairVerdict]]:
        """Yield each pair's attempts in fold order."""
        for run in self.folds.values():
            yield from run.attempts.values()

    def score(self, grades: Mapping[str, Grade]) -> tuple[dict[str, Any], list[GradedOutcome]]:
        """Use the same outcomes for the fold scores, plan totals and paired bootstrap."""
        row: dict[str, Any] = {
            "name": self.name,
            "combination": self.combination.name,
            "min_pass_votes": self.min_pass_votes,
            "is_baseline": self.is_baseline,
            "rejection": self.rejection,
            "folds": [],
        }
        if self.rejection:
            return row, []
        outcomes = []
        human = 0
        for number, run in self.folds.items():
            fold = []
            reviews = 0
            for attempts in run.attempts.values():
                first, last = attempts[0], attempts[-1]
                reviews += last.route is VerdictRoute.HUMAN
                fold.append(
                    GradedOutcome(
                        pair_id=first.pair_id,
                        group_id=first.group_id,
                        first_has_error=grades[build_item_id(first)].has_error,
                        first_passed=first.route is VerdictRoute.PASS,
                        repaired=len(attempts) > 1,
                        final_passed=last.route is VerdictRoute.PASS,
                        final_has_error=grades[build_item_id(last)].has_error,
                    )
                )
            row["folds"].append({"fold": number, **measure(fold, reviews, run.cost, run.latency_seconds)})
            outcomes.extend(fold)
            human += reviews
        cost = sum(run.cost for run in self.folds.values())
        latency = sum(run.latency_seconds for run in self.folds.values())
        return row | measure(outcomes, human, cost, latency), outcomes
