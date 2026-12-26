"""Renders the Calibration Report from the saved state of a run."""

from collections.abc import Mapping, Sequence
from typing import Any


def render_report(run_id: str, state: Mapping[str, Any], repeated_models: bool) -> str:
    """Render every finished step, and the reason when the last command stopped."""
    lines = [f"# Calibration report: {run_id}", ""]
    if repeated_models:
        lines += [
            "**This run repeated models: one model filled several roles. "
            "Its result is not evidence for a choice of models.**",
            "",
        ]
    if state.get("stopped"):
        lines += [f"**Stopped:** {state['stopped']}", ""]
    division = state["division"]
    lines += [
        "## Sample",
        "",
        f"- Held-out pairs: {len(division['held_out'])}",
        f"- Tuning pairs in each fold: {', '.join(str(len(fold)) for fold in division['folds'])}",
        "",
        "## Prompt refinement",
        "",
    ]
    lines += [_describe_round(number, each) for number, each in enumerate(state["rounds"], start=1)] or ["No round."]
    lines += ["", *_describe_grid(state.get("grid")), "", *_describe_final(state.get("final"))]
    lines += [
        "",
        "## Not measured yet",
        "",
        "- Text-only check: not measured.",
        "- Reference gap: not measured.",
        "",
        "Latency is the sum of the call latencies, so parallel judges count one after the other.",
    ]
    return "\n".join(lines) + "\n"


def _describe_round(number: int, each: Mapping[str, Any]) -> str:
    result = each.get("result")
    head = f"- Round {number}, {len(each['pair_ids'])} pairs:"
    if result is None:
        return f"{head} waiting for grades."
    verdict = "passed" if result["passed"] else "failed"
    if "reason" in result:
        return f"{head} {verdict}. {result['reason']}"
    return (
        f"{head} {verdict}. Fleiss' kappa {_number(result['kappa'])}, raw agreement "
        f"{_number(result['raw_agreement'])} on {result['items']} items ({result['excluded_items']} left out), "
        f"graded error share {_rate(result['errors'])}. Planted errors that judges failed: "
        f"{_rate(result['planted_caught'])}."
    )


def _describe_grid(grid: Mapping[str, Any] | None) -> list[str]:
    if grid is None:
        return ["## Grid", "", "Not finished."]
    rows = grid["rows"]
    chosen = grid["candidate"]
    lines = [
        "## Grid",
        "",
        f"Candidate: {chosen['name']}" if chosen else "**No candidate.** The final test cannot run.",
        "",
        *_table(rows),
        "",
        "### Reasons",
        "",
        *[f"- {row['name']}: {row['reason']}" for row in rows],
        "",
        "### Results by fold",
        "",
    ]
    lines += _table([{**fold, "name": f"{row['name']}, fold {fold['fold']}"} for row in rows for fold in row["folds"]])
    lines += [
        "",
        "### Each judge alone, first attempt",
        "",
        "| Judge | Recall | Precision |",
        "|---|---|---|",
        *[f"| {each['judge']} | {_rate(each['recall'])} | {_rate(each['precision'])} |" for each in grid["judges"]],
        "",
        "### Planted errors (apart from natural errors)",
        "",
        "| Judge | Kind | Recall |",
        "|---|---|---|",
        *[f"| {each['judge']} | {each['kind']} | {_rate(each['recall'])} |" for each in grid["planted"]],
    ]
    return lines


def _describe_final(final: Mapping[str, Any] | None) -> list[str]:
    if final is None:
        return ["## Final test", "", "Not finished."]
    lines = ["## Final test", "", "Passed." if not final["failures"] else "**Failed.** Nothing is locked.", ""]
    lines += [f"- {failure}" for failure in final["failures"]]
    lines += _table(final["rows"])
    for metric, difference in final["differences"].items():
        lines.append(
            f"- Change of {metric} from the baseline: {_number(difference['estimate'])} "
            f"[{_number(difference['lower'])}, {_number(difference['upper'])}]"
        )
    return lines


def _table(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = [
        "| Run | Pairs | Recall | Recall ≥ | Precision | Missed errors | Missed ≤ | Repair success | HUMAN "
        "| USD for each pair | Latency s |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        if "pairs" not in row:
            lines.append(f"| {row['name']} |" + " — |" * 10)
            continue
        cost = row["cost_per_pair"]
        lines.append(
            f"| {row['name']} | {row['pairs']} | {_rate(row['recall'])} | {_number(row['recall_bound'])} "
            f"| {_rate(row['precision'])} | {_rate(row['missed_errors'])} | {_number(row['missed_bound'])} "
            f"| {_rate(row['repair_success'])} | {_rate(row['human'])} "
            f"| {'—' if cost is None else f'{cost:.6f}'} | {_number(row['latency_per_pair'])} |"
        )
    return lines


def _rate(rate: Mapping[str, int]) -> str:
    if not rate["denominator"]:
        return "— (0)"
    return f"{rate['numerator'] / rate['denominator']:.3f} ({rate['numerator']}/{rate['denominator']})"


def _number(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"
