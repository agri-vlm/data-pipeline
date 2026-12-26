"""Offline calibration: the ordered steps that refine the prompts, choose a candidate and test it on held-out."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai.models import Model

from src.calibration.combination_runner import (
    CombinationRun,
    CombinationRunner,
    InvalidTranslation,
    ProviderFailure,
    RunCleanupError,
)
from src.calibration.grading_sheet import Grade, GradingItem, build_item_id, export_grading_sheet, load_grades
from src.calibration.locked_config import write_locked_config
from src.calibration.metrics import GradedOutcome, Rate, calculate_agreement, calculate_judge_metrics
from src.calibration.planted_errors import plant_errors
from src.calibration.report import render_report
from src.calibration.run_directory import RunBusy, RunDirectory
from src.calibration.sample_division import divide_sample
from src.calibration.schema import Combination
from src.calibration.selection import check_final, choose_candidate, measure
from src.inference.cached_model import ResponseStore
from src.ingestion.curated_pair import list_pair_ids, load_pairs
from src.translation.schema import TranslatedPair
from src.validation.schema import PairVerdict, VerdictRoute

if TYPE_CHECKING:
    # src.app_config imports the sections of this package, so only the type is needed here.
    from src.app_config import PipelineConfig

# The baseline always needs all three votes.
_BASELINE_VOTES = 3


class CalibrationError(Exception):
    """A command cannot continue. The message says what a person must do."""


# Compared by identity, because the settings of a candidate are a dict and cannot be hashed.
@dataclass(frozen=True, eq=False)
class _Plan:
    """One configuration to measure on a set of pairs."""

    combination: Combination
    min_pass_votes: int
    is_baseline: bool

    @property
    def name(self) -> str:
        return "baseline" if self.is_baseline else f"{self.combination.name}, {self.min_pass_votes} votes"

    @property
    def folder(self) -> str:
        return "baseline" if self.is_baseline else f"{self.combination.name}-{self.min_pass_votes}"


class CalibrationService:
    """Runs the steps of one calibration run. Each step stops for grades and continues when run again."""

    def __init__(self, config: PipelineConfig, models: Mapping[str, Model], root: Path, run_id: str) -> None:
        sections = ("calibration", "translation", "validation", "translation_rules", "glossary")
        if missing := [name for name in sections if getattr(config, name) is None]:
            raise CalibrationError(f"The config needs the sections: {', '.join(missing)}")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", run_id):
            raise CalibrationError("A run ID has at most 64 letters, digits, '_' and '-'")
        self._config = config
        self._settings = config.calibration
        self._baseline = _Plan(self._settings.baseline, _BASELINE_VOTES, is_baseline=True)
        self._models = models
        self._run_id = run_id
        self._directory = RunDirectory(root, run_id)

    async def refine(self) -> str:
        """Finish one refinement round of the current prompts (3.2)."""
        with self._open() as state:
            if state["grid_prompts_sha256"]:
                raise CalibrationError("The grid started, so the prompts are frozen. Start a new run to refine.")
            number, current = self._find_or_start_round(state)
            if current["result"] is None:
                sheet = self._directory.path / f"refine-round-{number}.csv"
                current["result"] = await self._judge_round(number, current["pair_ids"], sheet)
                if current["result"] is None:
                    return f"Grade {sheet}, then run the refine command again."
            if current["result"]["passed"]:
                return f"Round {number} passed. Run the grid command with these prompts."
            return f"Round {number} failed. See the report. Change the prompts to start a new round."

    async def grid(self) -> str:
        """Measure every combination and the baseline on the tuning pairs, then choose a candidate (3.3, 3.4)."""
        with self._open() as state:
            self._freeze_prompts(state)
            folds = self._get_remaining_folds(state)
            if not any(folds):
                raise CalibrationError("Refinement used every tuning pair, so the grid has none")
            plans = [
                _Plan(combination, votes, False)
                for combination in self._settings.list_combinations()
                for votes in self._settings.min_pass_votes_options
            ]
            plans.append(self._baseline)
            runs = await self._run_plans(plans, folds, "grid")
            if isinstance(runs[self._baseline], str):
                raise CalibrationError(f"The baseline cannot be measured: {runs[self._baseline]}")
            verdicts = self._collect_verdicts(runs)
            sheet = self._directory.path / "grid.csv"
            grades = self._read_grades(sheet, verdicts)
            if grades is None:
                return f"Grade {sheet}, then run the grid command again."
            rows = []
            for plan, result in runs.items():
                row, _ = self._measure_plan(plan, result, grades)
                rows.append(row)
            judges = self._measure_judges(runs, grades)
            planted = await self._measure_planted_errors(plans, verdicts, grades)
            winner = choose_candidate(rows, self._settings.thresholds)
            state["grid"] = {"rows": rows, "judges": judges, "planted": planted, "candidate": None}
            if winner is None:
                return "No candidate passes, so held-out stays unopened. See the report."
            state["grid"]["candidate"] = {key: winner[key] for key in ("name", "combination", "min_pass_votes")}
            return f"Candidate: {winner['name']}. Run the final command."

    async def final(self) -> str:
        """Test the candidate and the baseline on held-out, and lock the config when all rules pass (3.5)."""
        with self._open() as state:
            candidate, candidate_sha256 = self._read_candidate(state)
            self._open_held_out(state, candidate_sha256)
            state["final"] = None
            locked = self._directory.path / "locked.yaml"
            runs = await self._run_plans([candidate, self._baseline], [state["division"]["held_out"]], "final")
            invalid = [f"{plan.name}: {result}" for plan, result in runs.items() if isinstance(result, str)]
            if invalid:
                state["final"] = {"failures": invalid, "rows": [], "differences": {}}
            else:
                sheet = self._directory.path / "final.csv"
                grades = self._read_grades(sheet, self._collect_verdicts(runs))
                if grades is None:
                    return f"Grade {sheet}, then run the final command again."
                state["final"] = self._judge_final(candidate, runs, grades)
            if state["final"]["failures"]:
                locked.unlink(missing_ok=True)
                return "The final test failed, so nothing is locked. See the report."
            write_locked_config(
                self._config,
                candidate.combination,
                candidate.min_pass_votes,
                f"cal-{self._run_id}-{candidate_sha256[:8]}",
                locked,
            )
            return f"The final test passed. The locked config is {locked}."

    @contextmanager
    def _open(self) -> Iterator[dict[str, Any]]:
        """Lock the run, check that nothing pinned changed, and save the state and report afterwards."""
        try:
            with self._directory.lock(), closing(ResponseStore(self._directory.path / "responses.jsonl")) as store:
                state = self._load_state()
                self._runner = CombinationRunner(
                    self._models,
                    store,
                    self._config.translation,
                    self._config.validation,
                    self._config.translation_rules,
                    self._config.glossary,
                    self._settings.rank_judges(),
                )
                state["stopped"] = None
                try:
                    yield state
                except ProviderFailure as error:
                    state["stopped"] = f"A provider call failed: {error}. Run the command again."
                    raise CalibrationError(state["stopped"]) from error
                except (RunBusy, RunCleanupError) as error:
                    state["stopped"] = str(error)
                    raise CalibrationError(str(error)) from error
                except CalibrationError as error:
                    state["stopped"] = str(error)
                    raise
                finally:
                    self._save(state)
        except RunBusy as error:
            raise CalibrationError(str(error)) from error

    def _load_state(self) -> dict[str, Any]:
        pins = self._build_pins()
        state = self._directory.read_state()
        if state is not None:
            changed = [name for name, digest in pins.items() if state["pins"].get(name) != digest]
            if changed:
                raise CalibrationError(f"Changed since the run started: {', '.join(changed)}. Start a new run.")
            return state

        division = divide_sample(
            self._read_groups(),
            held_out_share=self._settings.held_out_share,
            fold_count=self._settings.fold_count,
            seed=self._settings.seed,
            excluded_groups=self._directory.find_opened_groups(),
        )
        state = {
            "pins": pins,
            "division": asdict(division),
            "rounds": [],
            "grid_prompts_sha256": None,
            "grid": None,
            "final": None,
        }
        self._save(state)
        return state

    def _build_pins(self) -> dict[str, str]:
        """Hash everything except the prompts that a result depends on."""
        config = self._config
        with config.translation.source.open("rb") as file:
            source_sha256 = hashlib.file_digest(file, "sha256").hexdigest()
        rules = config.translation_rules.model_dump(mode="json")
        images_root = config.validation.images_root
        return {
            "calibration settings": self._hash(self._settings.model_dump(mode="json")),
            "rules": self._hash(
                {
                    **{name: sorted(value) if isinstance(value, list) else value for name, value in rules.items()},
                    "images_root": None if images_root is None else str(images_root),
                }
            ),
            "glossary": self._hash([config.glossary.version, sorted(config.glossary.load().items())]),
            "source data": self._hash([source_sha256, config.translation.columns.model_dump(mode="json")]),
            "providers": self._hash({name: each.model_dump(mode="json") for name, each in config.providers.items()}),
        }

    def _read_groups(self) -> dict[str, str]:
        translation = self._config.translation
        pair_ids = list_pair_ids(translation.source, translation.columns)
        return {pair.pair_id: pair.group_id for pair in load_pairs(translation.source, pair_ids, translation.columns)}

    def _save(self, state: dict[str, Any]) -> None:
        self._directory.write_state(state)
        (self._directory.path / "report.md").write_text(
            render_report(self._run_id, state, self._settings.has_repeated_models()), encoding="utf-8"
        )

    def _find_or_start_round(self, state: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Return the round of the current prompts, or take a new sample for one."""
        prompts_sha256 = self._hash_prompts()
        for number, each in enumerate(state["rounds"], start=1):
            if each["prompts_sha256"] == prompts_sha256:
                return number, each
        unused = [pair_id for fold in self._get_remaining_folds(state) for pair_id in fold]
        size = self._settings.refinement_sample_size
        if len(unused) < size:
            raise CalibrationError(f"Only {len(unused)} tuning pairs are unused, and a round needs {size}")
        number = len(state["rounds"]) + 1
        unused.sort(key=lambda pair_id: self._hash([self._settings.seed, number, pair_id]))
        current = {"prompts_sha256": prompts_sha256, "pair_ids": sorted(unused[:size]), "result": None}
        state["rounds"].append(current)
        # Saved before the first call, so that the sample stays used.
        self._save(state)
        return number, current

    @staticmethod
    def _get_remaining_folds(state: Mapping[str, Any]) -> list[list[str]]:
        used = {pair_id for each in state["rounds"] for pair_id in each["pair_ids"]}
        return [[pair_id for pair_id in fold if pair_id not in used] for fold in state["division"]["folds"]]

    async def _judge_round(self, number: int, pair_ids: Sequence[str], sheet: Path) -> dict[str, Any] | None:
        """Translate the sample, vote on it and on planted copies, and compare with the grades.

        Returns:
            The result of the round, or None while the sheet waits for grades.
        """
        refinement = self._settings.refinement_models
        folder = self._directory.path / "runs" / "refine"
        try:
            translations = await self._runner.translate(refinement.translator, pair_ids, folder, f"round{number}")
        except InvalidTranslation as error:
            return {"passed": False, "reason": f"The translator gave invalid output: {error}"}
        planted = plant_errors(translations, self._config.glossary.load(), seed=self._settings.seed)
        seats = self._runner.seat_judges(refinement.judges)
        ballots = await self._runner.vote(seats, [*translations, *(each.pair for each in planted)])
        grades = self._read_grades(sheet, translations)
        if grades is None:
            return None
        complete = [
            [vote.vote == "pass" for vote in votes]
            for votes in ballots
            if all(vote.status == "valid" for vote in votes)
        ]
        agreement = calculate_agreement(complete) if complete else None
        errors = Rate(sum(grades[self._get_item_id(pair)].has_error for pair in translations), len(translations))
        copies = [vote for votes in ballots[len(translations) :] for vote in votes if vote.status == "valid"]
        kappa = agreement.kappa if agreement else None
        thresholds = self._settings.thresholds
        return {
            "passed": kappa is not None
            and kappa >= thresholds.agreement_floor
            and errors.value <= thresholds.refinement_error_ceiling,
            "kappa": kappa,
            "raw_agreement": agreement.raw_agreement if agreement else None,
            "items": len(complete),
            "excluded_items": len(ballots) - len(complete),
            "errors": asdict(errors),
            "planted_caught": asdict(Rate(sum(vote.vote == "fail" for vote in copies), len(copies))),
        }

    def _read_grades(self, sheet: Path, pairs: Sequence[TranslatedPair]) -> dict[str, Grade] | None:
        """Export the sheet and return None the first time, and read the grades after that."""
        items = [self._build_item(pair) for pair in pairs]
        if not sheet.exists():
            export_grading_sheet(items, sheet, seed=self._settings.seed)
            return None
        try:
            return load_grades(sheet, items)
        except ValueError as error:
            raise CalibrationError(str(error)) from error

    @classmethod
    def _get_item_id(cls, pair: TranslatedPair) -> str:
        return build_item_id(cls._build_item(pair))

    @staticmethod
    def _build_item(pair: TranslatedPair) -> GradingItem:
        return GradingItem(**pair.model_dump(include=set(GradingItem.model_fields)))

    def _freeze_prompts(self, state: dict[str, Any]) -> None:
        prompts_sha256 = self._hash_prompts()
        passed = any(
            each["prompts_sha256"] == prompts_sha256 and each["result"] and each["result"]["passed"]
            for each in state["rounds"]
        )
        if not passed:
            raise CalibrationError("No refinement round passed with the current prompts. Run the refine command.")
        if state["grid_prompts_sha256"] not in (None, prompts_sha256):
            raise CalibrationError("The prompts changed after the grid started. Start a new run.")
        state["grid_prompts_sha256"] = prompts_sha256
        # An unfinished grid must not leave an old candidate for the final test.
        state["grid"] = None

    def _hash_prompts(self) -> str:
        return self._hash([self._config.translation.prompt, self._config.validation.judge_prompt])

    async def _run_plans(
        self, plans: Sequence[_Plan], parts: Sequence[Sequence[str]], phase: str
    ) -> dict[_Plan, dict[int, CombinationRun] | str]:
        """Run the plans concurrently. A plan with invalid translator output gives its reason instead of runs."""

        async def run_plan(plan: _Plan) -> dict[int, CombinationRun] | str:
            folder = self._directory.path / "runs" / phase / plan.folder
            try:
                return {
                    number: await self._runner.run(
                        plan.combination, plan.min_pass_votes, pair_ids, folder, f"fold{number}"
                    )
                    for number, pair_ids in enumerate(parts, start=1)
                    if pair_ids
                }
            except InvalidTranslation as error:
                return f"invalid output of the translator: {error}"

        # Wait for every plan, so that no paid response is lost when one of them fails.
        results = await asyncio.gather(*(run_plan(plan) for plan in plans), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return dict(zip(plans, results, strict=True))

    @staticmethod
    def _collect_verdicts(runs: Mapping[_Plan, dict[int, CombinationRun] | str]) -> list[PairVerdict]:
        return [
            verdict
            for folds in runs.values()
            if not isinstance(folds, str)
            for run in folds.values()
            for attempts in run.attempts.values()
            for verdict in attempts
        ]

    def _measure_plan(
        self, plan: _Plan, runs: dict[int, CombinationRun] | str, grades: Mapping[str, Grade]
    ) -> tuple[dict[str, Any], list[GradedOutcome]]:
        """Keep the same graded outcomes for the fold metrics, plan totals and paired bootstrap."""
        row: dict[str, Any] = {
            "name": plan.name,
            "combination": plan.combination.name,
            "min_pass_votes": plan.min_pass_votes,
            "is_baseline": plan.is_baseline,
            "rejection": runs if isinstance(runs, str) else None,
            "folds": [],
        }
        if isinstance(runs, str):
            return row, []
        outcomes = []
        human = 0
        for number, run in runs.items():
            fold = self._build_outcomes(run, grades)
            reviews = sum(attempts[-1].route is VerdictRoute.HUMAN for attempts in run.attempts.values())
            row["folds"].append({"fold": number, **measure(fold, reviews, run.cost, run.latency_seconds)})
            outcomes.extend(fold)
            human += reviews
        cost = sum(run.cost for run in runs.values())
        latency = sum(run.latency_seconds for run in runs.values())
        return row | measure(outcomes, human, cost, latency), outcomes

    def _build_outcomes(self, run: CombinationRun, grades: Mapping[str, Grade]) -> list[GradedOutcome]:
        return [
            GradedOutcome(
                pair_id=pair_id,
                group_id=attempts[0].group_id,
                first_has_error=grades[self._get_item_id(attempts[0])].has_error,
                first_passed=attempts[0].route is VerdictRoute.PASS,
                repaired=len(attempts) > 1,
                final_passed=attempts[-1].route is VerdictRoute.PASS,
                final_has_error=grades[self._get_item_id(attempts[-1])].has_error,
            )
            for pair_id, attempts in run.attempts.items()
        ]

    def _measure_judges(
        self, runs: Mapping[_Plan, dict[int, CombinationRun] | str], grades: Mapping[str, Grade]
    ) -> list[dict[str, Any]]:
        """The recall and precision of each judge on the first translations that it voted on."""
        votes: dict[str, dict[str, tuple[bool, bool]]] = {}
        for plan, folds in runs.items():
            if isinstance(folds, str):
                continue
            labels = {seat.role: seat.label for seat in self._runner.seat_judges(plan.combination.judges)}
            first_attempts = (attempts[0] for run in folds.values() for attempts in run.attempts.values())
            for first in first_attempts:
                item_id = self._get_item_id(first)
                for vote in first.judge_votes:
                    if vote.status != "valid":
                        continue
                    items = votes.setdefault(labels[vote.role], {})
                    items[item_id] = (grades[item_id].has_error, vote.vote == "fail")
        results = []
        for label, items in sorted(votes.items()):
            recall, precision = calculate_judge_metrics(list(items.values()))
            results.append({"judge": label, "recall": asdict(recall), "precision": asdict(precision)})
        return results

    async def _measure_planted_errors(
        self, plans: Sequence[_Plan], verdicts: Sequence[PairVerdict], grades: Mapping[str, Grade]
    ) -> list[dict[str, Any]]:
        """Plant errors in one correct translation of each pair and count which judges fail them."""
        correct: dict[str, PairVerdict] = {}
        for verdict in sorted(verdicts, key=lambda each: (each.pair_id, self._get_item_id(each))):
            if not grades[self._get_item_id(verdict)].has_error:
                correct.setdefault(verdict.pair_id, verdict)
        planted = plant_errors(list(correct.values()), self._config.glossary.load(), seed=self._settings.seed)
        seats = {
            seat.label: seat for plan in plans for seat in self._runner.seat_judges(plan.combination.judges)
        }.values()
        # Each judge votes under its own label, because roles repeat between combinations.
        ballots = await self._runner.vote(
            [replace(seat, role=seat.label) for seat in seats],
            [each.pair for each in planted],
        )
        caught: dict[tuple[str, str], list[bool]] = {}
        for error, votes in zip(planted, ballots, strict=True):
            for vote in votes:
                if vote.status == "valid":
                    caught.setdefault((vote.role, error.kind.value), []).append(vote.vote == "fail")
        return [
            {"judge": judge, "kind": kind, "recall": asdict(Rate(sum(fails), len(fails)))}
            for (judge, kind), fails in sorted(caught.items())
        ]

    def _read_candidate(self, state: Mapping[str, Any]) -> tuple[_Plan, str]:
        chosen = state["grid"] and state["grid"]["candidate"]
        if not chosen:
            raise CalibrationError("There is no candidate. Finish the grid command first.")
        if state["grid_prompts_sha256"] != self._hash_prompts():
            raise CalibrationError("The prompts changed after the grid. Start a new run.")
        combinations = {each.name: each for each in self._settings.list_combinations()}
        candidate = _Plan(combinations[chosen["combination"]], chosen["min_pass_votes"], False)
        digest = self._hash(
            [
                state["pins"],
                state["grid_prompts_sha256"],
                candidate.combination.model_dump(mode="json"),
                candidate.min_pass_votes,
            ]
        )
        return candidate, digest

    def _open_held_out(self, state: Mapping[str, Any], candidate_sha256: str) -> None:
        """Write the held-out marker before the first call, or check that it names the same candidate."""
        if marker := self._directory.read_marker():
            if marker["candidate_sha256"] != candidate_sha256:
                raise CalibrationError("Held-out is already open for another candidate. Start a new run.")
            return
        groups = self._read_groups()
        group_ids = {groups[pair_id] for pair_id in state["division"]["held_out"]}
        if not self._directory.claim_held_out(candidate_sha256, group_ids):
            raise CalibrationError("Another run opened some of these held-out groups. Start a new run.")

    def _judge_final(
        self,
        candidate: _Plan,
        runs: Mapping[_Plan, dict[int, CombinationRun]],
        grades: Mapping[str, Grade],
    ) -> dict[str, Any]:
        candidate_row, candidate_outcomes = self._measure_plan(candidate, runs[candidate], grades)
        baseline_row, baseline_outcomes = self._measure_plan(self._baseline, runs[self._baseline], grades)
        differences, failures = check_final(
            candidate_outcomes,
            baseline_outcomes,
            candidate_row,
            self._settings.thresholds,
            resamples=self._settings.bootstrap_resamples,
            seed=self._settings.seed,
        )
        return {"failures": failures, "rows": [candidate_row, baseline_row], "differences": differences}

    @staticmethod
    def _hash(value: object) -> str:
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
