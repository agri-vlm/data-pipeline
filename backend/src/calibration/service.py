"""Calibration: the ordered steps that refine the prompts, choose a candidate and test it on held-out."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model

from src.calibration.calibration_plan import CalibrationPlan
from src.calibration.combination_runner import CombinationRunner, ProviderFailure
from src.calibration.grading_sheet import BlindSheet, Grade, build_item_id
from src.calibration.locked_config import update_locked_config
from src.calibration.metrics import calculate_judge_metrics
from src.calibration.planted_errors import plant_errors
from src.calibration.report import render_report
from src.calibration.run_directory import RunDirectory
from src.calibration.schema import CalibrationError, CalibrationRun, CalibrationStep, GradeSubmission, RefineRoundResult
from src.calibration.selection import check_final, choose_candidate
from src.prompts.store import hash_prompt
from src.runs.policy import hash_json
from src.statistics import Rate, calculate_agreement
from src.validation.schema import PairVerdict

if TYPE_CHECKING:
    # src.app_config imports the sections of this package, so only the type is needed here.
    from src.app_config import PipelineConfig


class CalibrationService:
    """Runs the steps of one calibration run. Each step stops for grades and continues when run again."""

    def __init__(self, config: PipelineConfig, models: Mapping[str, Model], directory: RunDirectory) -> None:
        sections = ("calibration", "translation", "validation", "translation_rules", "glossary")
        if missing := [name for name in sections if getattr(config, name) is None]:
            raise CalibrationError(f"The config needs the sections: {', '.join(missing)}")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", directory.run_id):
            raise CalibrationError("A run ID has at most 64 letters, digits, '_' and '-'")
        self._config = config
        self._settings = config.calibration
        self._baseline_votes = len(self._settings.baseline.judges)
        self._prompts_sha256 = hash_json([config.translation.prompt, config.validation.judge_prompt])
        self._models = models
        self._directory = directory

    def read_run(self) -> CalibrationRun:
        """Read an existing CLI or console run without starting a trial."""
        if not self._directory.path.exists():
            return CalibrationRun(run_id=self._directory.run_id, step="refine", status="new")
        with self._directory.lock():
            return self._describe_run()

    def _describe_run(self) -> CalibrationRun:
        state = self._directory.read_state()
        run = CalibrationRun(run_id=self._directory.run_id, step="refine", status="ready")
        if not state:
            return run
        run.selection_id = state["pins"].get("selection")
        sheet = self._select_step(run, state)
        if sheet and sheet.exists():
            grades = BlindSheet.read(sheet)
            if any(item.has_error is None for item in grades.items):
                # Withhold the candidate and report while the person grades translations.
                run.status, run.sheet, run.candidate = "waiting_for_grades", grades, None
                return run
            # All grades are saved. The next step action calculates the result from saved responses.
            run.result_pending = True
        run.report = render_report(self._directory.run_id, state, self._settings.has_repeated_models())
        return run

    def _select_step(self, run: CalibrationRun, state: dict[str, Any]) -> Path | None:
        """Find the next action and its grading sheet, including runs started from the CLI."""
        grid = state["grid"]
        if grid:
            if not grid["candidate"]:
                run.step, run.status = "grid", "failed"
                return None
            run.step, run.candidate = "final", grid["candidate"]["name"]
            if not state["final"]:
                return self._directory.path / "final.csv"
            if state["final"]["failures"]:
                run.status = "failed"
            else:
                run.policy_version = self._directory.read_locked_policy()
                run.status = "locked"
            return None
        if state["grid_prompts_sha256"]:
            run.step = "grid"
            return self._directory.path / "grid.csv"

        prompts = self._prompts_sha256
        for number, current in enumerate(state["rounds"], start=1):
            if current["prompts_sha256"] != prompts:
                continue
            if current["result"] is None:
                return self._directory.path / f"refine-round-{number}.csv"
            result = current["result"]
            run.round_result = RefineRoundResult(
                passed=result["passed"],
                kappa=result.get("kappa"),
                raw_agreement=result.get("raw_agreement"),
                agreement_floor=self._settings.thresholds.agreement_floor,
            )
            if result["passed"]:
                run.step = "grid"
            else:
                run.status = "failed"
            break
        return None

    def save_grades(self, submission: GradeSubmission) -> CalibrationRun:
        """Check the run and sheet again under the same lock as the CLI."""
        with self._directory.lock():
            run = self._describe_run()
            if run.sheet is None or run.sheet.revision != submission.revision:
                raise CalibrationError("The grading sheet changed. Open the run again.")
            run.sheet.save(submission.grades)
            return self._describe_run()

    async def run_step(self, step: CalibrationStep) -> CalibrationRun:
        """Start or resume only the step available in the console."""
        run = self.read_run()
        if run.status not in ("new", "ready") or run.step != step:
            raise CalibrationError("This step is unavailable. Open the run again.")
        commands = {"refine": self.refine, "grid": self.grid, "final": self.final}
        await commands[step]()
        return self.read_run()

    async def refine(self) -> str:
        """Finish one refinement round of the current prompts (3.2)."""
        with self._open() as state:
            if state["grid_prompts_sha256"]:
                raise CalibrationError("The grid started, so the prompts are frozen. Start a new run to refine.")
            number, current = self._find_or_start_round(state)
            if current["result"] is None:
                sheet = f"refine-round-{number}.csv"
                current["result"] = await self._judge_round(number, current["pair_ids"], sheet)
                if current["result"] is None:
                    return f"Grade {self._directory.path / sheet}, then run the refine command again."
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
                CalibrationPlan(combination, votes)
                for combination in self._settings.list_combinations()
                for votes in self._settings.min_pass_votes_options
            ]
            baseline = CalibrationPlan(self._settings.baseline, self._baseline_votes, is_baseline=True)
            plans.append(baseline)
            verdicts = await self._run_plans(plans, folds, "grid")
            if baseline.rejection:
                raise CalibrationError(f"The baseline cannot be measured: {baseline.rejection}")
            sheet = "grid.csv"
            grades = self._directory.read_grades(sheet, verdicts, self._settings.seed)
            if grades is None:
                return f"Grade {self._directory.path / sheet}, then run the grid command again."
            rows = [plan.score(grades)[0] for plan in plans]
            judges = self._measure_judges(plans, grades)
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
            held_out = state["division"]["held_out"]
            self._directory.open_held_out(candidate_sha256, held_out, self._config.translation)
            state["final"] = None
            baseline = CalibrationPlan(self._settings.baseline, self._baseline_votes, is_baseline=True)
            plans = [candidate, baseline]
            verdicts = await self._run_plans(plans, [held_out], "final")
            invalid = [f"{plan.name}: {plan.rejection}" for plan in plans if plan.rejection]
            if invalid:
                state["final"] = {"failures": invalid, "rows": [], "differences": {}}
            else:
                sheet = "final.csv"
                grades = self._directory.read_grades(sheet, verdicts, self._settings.seed)
                if grades is None:
                    return f"Grade {self._directory.path / sheet}, then run the final command again."
                row, outcomes = candidate.score(grades)
                baseline_row, baseline_outcomes = baseline.score(grades)
                differences, failures = check_final(
                    outcomes,
                    baseline_outcomes,
                    row,
                    self._settings.thresholds,
                    resamples=self._settings.bootstrap_resamples,
                    seed=self._settings.seed,
                )
                state["final"] = {"failures": failures, "rows": [row, baseline_row], "differences": differences}
            locked = update_locked_config(
                self._config,
                None if state["final"]["failures"] else candidate,
                f"cal-{self._directory.run_id}-{candidate_sha256[:8]}",
                self._directory.path / "locked.yaml",
            )
            if locked is None:
                return "The final test failed, so nothing is locked. See the report."
            state["final"]["config_sha256"] = hashlib.sha256(locked.read_bytes()).hexdigest()
            return f"The final test passed. The locked config is {locked}."

    @contextmanager
    def _open(self) -> Iterator[dict[str, Any]]:
        """Lock the run, check that nothing pinned changed, and save the state and report afterwards."""
        with self._directory.open() as store:
            state = self._directory.load_state(self._config)
            self._runner = CombinationRunner(self._config, self._models, self._directory, store)
            state["stopped"] = None
            try:
                yield state
            except (ModelAPIError, ProviderFailure) as error:
                state["stopped"] = f"A provider call failed: {error}. Run the command again."
                raise CalibrationError(state["stopped"]) from error
            except CalibrationError as error:
                state["stopped"] = str(error)
                raise
            finally:
                self._directory.write_state(state, self._settings)

    def _find_or_start_round(self, state: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Return the round of the current prompts, or take a new sample for one."""
        for number, each in enumerate(state["rounds"], start=1):
            if each["prompts_sha256"] == self._prompts_sha256:
                return number, each
        unused = [pair_id for fold in self._get_remaining_folds(state) for pair_id in fold]
        size = self._settings.refinement_sample_size
        if len(unused) < size:
            raise CalibrationError(f"Only {len(unused)} tuning pairs are unused, and a round needs {size}")
        number = len(state["rounds"]) + 1
        unused.sort(key=lambda pair_id: hash_json([self._settings.seed, number, pair_id]))
        current = {
            "prompts_sha256": self._prompts_sha256,
            "pair_ids": sorted(unused[:size]),
            "result": None,
            "translation_prompt": self._config.translation.prompt,
            "validation_prompt": self._config.validation.judge_prompt,
            "translation_prompt_sha256": hash_prompt(self._config.translation.prompt),
            "validation_prompt_sha256": hash_prompt(self._config.validation.judge_prompt),
            "models": {
                "translator": self._settings.refinement_models.translator.model,
                "judges": [judge.model for judge in self._settings.refinement_models.judges],
            },
        }
        state["rounds"].append(current)
        # Saved before the first call, so that the sample stays used.
        self._directory.write_state(state, self._settings)
        return number, current

    @staticmethod
    def _get_remaining_folds(state: Mapping[str, Any]) -> list[list[str]]:
        used = {pair_id for each in state["rounds"] for pair_id in each["pair_ids"]}
        return [[pair_id for pair_id in fold if pair_id not in used] for fold in state["division"]["folds"]]

    async def _judge_round(self, number: int, pair_ids: Sequence[str], sheet: str) -> dict[str, Any] | None:
        """Translate the sample, vote on it and on planted copies, and compare with the grades.

        Returns:
            The result of the round, or None while the sheet waits for grades.
        """
        refinement = self._settings.refinement_models
        batch = Path("refine") / f"round{number}"
        try:
            translations = await self._runner.translate(refinement.translator, pair_ids, batch)
        except UnexpectedModelBehavior as error:
            return {"passed": False, "reason": f"The translator gave invalid output: {error}"}
        planted = plant_errors(translations, self._config.glossary.load(), seed=self._settings.seed)
        seats = self._runner.seat_judges(refinement.judges)
        ballots = await self._runner.vote(seats, [*translations, *(each.pair for each in planted)])
        grades = self._directory.read_grades(sheet, translations, self._settings.seed)
        if grades is None:
            return None
        complete = [
            [vote.vote == "pass" for vote in votes]
            for votes in ballots
            if all(vote.status == "valid" for vote in votes)
        ]
        agreement = calculate_agreement(complete) if complete else None
        errors = Rate(sum(grades[build_item_id(pair)].has_error for pair in translations), len(translations))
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

    def _freeze_prompts(self, state: dict[str, Any]) -> None:
        passed = any(
            each["prompts_sha256"] == self._prompts_sha256 and each["result"] and each["result"]["passed"]
            for each in state["rounds"]
        )
        if not passed:
            raise CalibrationError("No refinement round passed with the current prompts. Run the refine command.")
        if state["grid_prompts_sha256"] not in (None, self._prompts_sha256):
            raise CalibrationError("The prompts changed after the grid started. Start a new run.")
        state["grid_prompts_sha256"] = self._prompts_sha256
        state["grid_translation_prompt"] = self._config.translation.prompt
        state["grid_validation_prompt"] = self._config.validation.judge_prompt
        state["grid_translation_prompt_sha256"] = hash_prompt(self._config.translation.prompt)
        state["grid_validation_prompt_sha256"] = hash_prompt(self._config.validation.judge_prompt)
        # An unfinished grid must not leave an old candidate for the final test.
        state["grid"] = None

    async def _run_plans(
        self, plans: Sequence[CalibrationPlan], folds: Sequence[Sequence[str]], phase: str
    ) -> list[PairVerdict]:
        # Wait for every plan so that a failure cannot lose another plan's paid response.
        results = await asyncio.gather(
            *(plan.run(self._runner, folds, phase) for plan in plans), return_exceptions=True
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return [verdict for plan in plans for attempts in plan.attempts for verdict in attempts]

    def _measure_judges(self, plans: Sequence[CalibrationPlan], grades: Mapping[str, Grade]) -> list[dict[str, Any]]:
        """The recall and precision of each judge on the first translations that it voted on."""
        votes: dict[str, dict[str, tuple[bool, bool]]] = {}
        for plan in plans:
            labels = {seat.role: seat.label for seat in self._runner.seat_judges(plan.combination.judges)}
            for attempts in plan.attempts:
                first = attempts[0]
                item_id = build_item_id(first)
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
        self, plans: Sequence[CalibrationPlan], verdicts: Sequence[PairVerdict], grades: Mapping[str, Grade]
    ) -> list[dict[str, Any]]:
        """Plant errors in one correct translation of each pair and count which judges fail them."""
        correct: dict[str, PairVerdict] = {}
        for verdict in sorted(verdicts, key=lambda each: (each.pair_id, build_item_id(each))):
            if not grades[build_item_id(verdict)].has_error:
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

    def _read_candidate(self, state: Mapping[str, Any]) -> tuple[CalibrationPlan, str]:
        chosen = state["grid"] and state["grid"]["candidate"]
        if not chosen:
            raise CalibrationError("There is no candidate. Finish the grid command first.")
        if state["grid_prompts_sha256"] != self._prompts_sha256:
            raise CalibrationError("The prompts changed after the grid. Start a new run.")
        combinations = {each.name: each for each in self._settings.list_combinations()}
        candidate = CalibrationPlan(combinations[chosen["combination"]], chosen["min_pass_votes"])
        digest = hash_json(
            [
                state["pins"],
                state["grid_prompts_sha256"],
                candidate.combination.model_dump(mode="json"),
                candidate.min_pass_votes,
            ]
        )
        return candidate, digest
