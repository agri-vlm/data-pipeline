"""Step 6, part 2: check the exported files. This module does not use the code of the cleaning steps.

Each check also runs on a copy with a planted error and must find that error.
Writes `gates_report.json` to the release folder.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import pandas as pd

from src.curation.settings import CurationSettings
from src.curation.workspace import SPLITS, Workspace, write_json

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CheckInput:
    """One exported view with the files that its checks compare."""

    settings: CurationSettings
    images: pd.DataFrame
    pairs: pd.DataFrame
    ledger: pd.DataFrame
    source_pair_ids: frozenset[str]
    source_question_mix: pd.Series
    removed: pd.DataFrame
    strong_matches: pd.DataFrame


@dataclass(frozen=True)
class CheckResult:
    """`passed` is None when the check only informs."""

    passed: bool | None
    detail: str


def check_groups(data: CheckInput) -> CheckResult:
    splits = data.images.groupby("split_group_id").split.nunique()
    crossing = int((splits > 1).sum())
    return CheckResult(crossing == 0, f"{crossing} same-leaf or duplicate groups are in more than one split")


def check_integrity(data: CheckInput) -> CheckResult:
    images, pairs = data.images, data.pairs
    errors = []
    if not images.image_id.is_unique:
        errors.append("repeated image_id")
    if not pairs.qa_id.is_unique:
        errors.append("repeated qa_id")
    if orphans := int((~pairs.image_id.isin(set(images.image_id))).sum()):
        errors.append(f"{orphans} pairs without an image")
    image_splits = pairs.image_id.map(images.drop_duplicates("image_id").set_index("image_id").split)
    if moved := int((image_splits != pairs.split).sum()):
        errors.append(f"{moved} pairs in another split than their image")
    if not set(images.split) <= set(SPLITS):
        errors.append("unknown split")
    if (pairs.lang != "en").any():
        errors.append("language is not en")
    if ((pairs.question.str.strip() == "") | (pairs.answer.str.strip() == "")).any():
        errors.append("empty question or answer")
    return CheckResult(not errors, "; ".join(errors) or "ok")


def check_dropped_items(data: CheckInput) -> CheckResult:
    dropped = data.ledger[data.ledger.action == "drop"]
    dropped_images = set(dropped[dropped.entity == "image"].id)
    dropped_pairs = set(dropped[dropped.entity == "qa"].id)
    counts = (
        len(dropped_images & set(data.images.image_id)),
        len(dropped_pairs & set(data.pairs.qa_id)),
        len(dropped_images & set(data.pairs.image_id)),
    )
    return CheckResult(
        not any(counts),
        "dropped images still present: {}, dropped pairs still present: {}, pairs on a dropped image: {}".format(
            *counts
        ),
    )


def check_ledger(data: CheckInput) -> CheckResult:
    """Each source pair is either kept or dropped once."""
    rows = data.ledger[(data.ledger.action == "drop") & (data.ledger.entity == "qa")].id
    dropped, kept = set(rows), set(data.pairs.qa_id)
    counts = (
        len(dropped & kept),
        len(data.source_pair_ids - dropped - kept),
        len((dropped | kept) - data.source_pair_ids),
        int(rows.duplicated().sum()),
    )
    return CheckResult(
        not any(counts), "kept and dropped: {}, missing: {}, unknown: {}, dropped twice: {}".format(*counts)
    )


def check_redundancy(data: CheckInput) -> CheckResult:
    """No two kept images of one split and class match directly, and no image is removed for being typical."""
    threshold = data.settings.selection.redundant_min_inliers
    places = data.images.drop_duplicates("image_id").set_index("image_id")[["split", "class_id"]]
    matches = data.strong_matches
    matches = matches[
        (matches.inliers >= threshold) & matches.a_id.isin(places.index) & matches.b_id.isin(places.index)
    ]
    first = places.loc[matches.a_id].reset_index(drop=True)
    second = places.loc[matches.b_id].reset_index(drop=True)
    remaining = int((first == second).all(axis=1).sum())
    typical = int((data.removed.removed_tier == "T4").sum())
    return CheckResult(
        not remaining and not typical,
        f"{remaining} kept pairs match at {threshold} inliers or more, {typical} images removed as too typical",
    )


def check_question_mix(data: CheckInput) -> CheckResult:
    limit = data.settings.checks.question_mix_max_shift
    mix = data.pairs.question_category.value_counts(normalize=True).reindex(data.source_question_mix.index).fillna(0)
    shift = float((mix - data.source_question_mix).abs().max() * 100)
    return CheckResult(shift <= limit, f"the largest shift is {shift:.2f} percentage points, the limit is {limit}")


def report_class_coverage(data: CheckInput) -> CheckResult:
    limit = data.settings.selection.class_loss_warning
    classes = set(data.images.class_id)
    without_test = sorted(classes - set(data.images[data.images.split == "test"].class_id))
    sizes = pd.concat([data.images.class_id, data.removed.class_id]).value_counts()
    lost = data.removed[data.removed.removed_tier.isin(["T1", "T2"])].class_id.value_counts()
    lost_share = lost.reindex(sizes.index).fillna(0) / sizes
    reduced = lost_share[lost_share > limit].round(2).to_dict()
    return CheckResult(
        None,
        f"{len(without_test)} of {len(classes)} classes have no test image: {without_test}; "
        f"{len(reduced)} classes lost more than {limit:.0%} of their images to T1 and T2: {reduced}",
    )


Check = Callable[[CheckInput], CheckResult]
CHECKS: dict[str, Check] = {
    "groups_in_one_split": check_groups,
    "integrity": check_integrity,
    "dropped_items_absent": check_dropped_items,
    "ledger_complete": check_ledger,
    "no_redundant_images": check_redundancy,
    "question_mix": check_question_mix,
    "class_coverage": report_class_coverage,
}


def run(workspace: Workspace, *, skip_leakage: bool = False) -> bool:
    """Check all views and return the overall result. A skipped leakage check counts as failed."""
    release = workspace.release_dir
    settings = CurationSettings.model_validate_json((release / "params.json").read_text(encoding="utf-8"))
    results: dict[str, dict[str, CheckResult]] = {}
    final = _load_view(workspace, settings, "final")
    results["final"] = {name: check(final) for name, check in CHECKS.items()}
    self_test = find_planted_errors(final)
    for name in ("audited", "orig_split"):
        view = _load_view(workspace, settings, name)
        results[name] = {"integrity": check_integrity(view), "groups_in_one_split": check_groups(view)}
    # The published split is known to leak, so this view only reports the number.
    results["orig_split"]["groups_in_one_split"] = replace(results["orig_split"]["groups_in_one_split"], passed=None)

    report: dict[str, Any] = {}
    if skip_leakage:
        results["final"]["same_leaf_leakage"] = CheckResult(False, "skipped, so this build must not be released")
    else:
        from src.curation.leakage import check_leakage  # Needs the image models.

        leakage = check_leakage(workspace, settings)
        results["final"]["same_leaf_leakage"] = CheckResult(leakage["pass"], leakage["detail"])
        self_test["same_leaf_copy_in_train"] = leakage["self_test"]["pass"]
        report["same_leaf_leak"] = leakage
    passed = all(self_test.values()) and all(
        result.passed is not False for view in results.values() for result in view.values()
    )
    report |= {
        view: {name: {"pass": result.passed, "detail": result.detail} for name, result in checks.items()}
        for view, checks in results.items()
    }
    write_json(release / "gates_report.json", report | {"self_test": self_test, "all_pass": passed})
    for view, checks in results.items():
        for name, result in checks.items():
            status = {True: "PASS", False: "FAIL", None: "INFO"}[result.passed]
            logger.info("Check: %s %s %s: %s", status, view, name, result.detail)
    for name, found in self_test.items():
        if not found:
            logger.error("Check: the planted error %s was not found", name)
    return passed


def find_planted_errors(data: CheckInput) -> dict[str, bool]:
    """Plant one error at a time in a copy, and tell if its check fails."""
    images, pairs, ledger = data.images, data.pairs, data.ledger
    dropped = ledger[(ledger.action == "drop") & (ledger.entity == "qa")]
    image, pair = images.iloc[[0]], pairs.iloc[[0]]
    other_split = "train" if image.split.iloc[0] == "test" else "test"
    copy_source = image.image_id.iloc[0]
    strong_match = pd.DataFrame(
        {
            "a_id": [copy_source],
            "b_id": ["planted-copy"],
            "inliers": [10 * data.settings.selection.redundant_min_inliers],
        }
    )
    typical = image[["image_id", "class_id", "split", "n_qa"]].assign(image_id="planted-typical", removed_tier="T4")
    top_category = pairs.question_category.value_counts().index[0]
    planted: dict[str, tuple[Check, dict[str, pd.DataFrame]]] = {
        "group_in_two_splits": (
            check_groups,
            {"images": pd.concat([images, image.assign(image_id="planted", split=other_split)])},
        ),
        "pair_without_image": (
            check_integrity,
            {"pairs": pd.concat([pairs, pair.assign(qa_id="planted", image_id="missing")])},
        ),
        "missing_category": (check_question_mix, {"pairs": pairs[pairs.question_category != top_category]}),
        "redundant_copy": (
            check_redundancy,
            {
                "images": pd.concat([images, image.assign(image_id="planted-copy")]),
                "strong_matches": pd.concat([data.strong_matches, strong_match]),
            },
        ),
        "typical_image_removed": (check_redundancy, {"removed": pd.concat([data.removed, typical])}),
    }
    if len(dropped):
        returned = pair.assign(qa_id=dropped.id.iloc[0])
        planted["dropped_pair_returned"] = (check_dropped_items, {"pairs": pd.concat([pairs, returned])})
        planted["ledger_row_missing"] = (check_ledger, {"ledger": ledger.drop(index=dropped.index[0])})
    return {name: check(replace(data, **changes)).passed is False for name, (check, changes) in planted.items()}


def _load_view(workspace: Workspace, settings: CurationSettings, view: str) -> CheckInput:
    release = workspace.release_dir
    ledger = pd.read_parquet(release / "ledger.parquet").reset_index(drop=True)
    pairs = pd.read_parquet(release / view / "qa.parquet")
    source = pd.concat(
        pd.read_parquet(
            workspace.raw_data_dir / f"{split}.parquet",
            columns=["qa_id", "dataset_source", "question_text", "question_category"],
        )
        for split in SPLITS
    )
    kept_block = source[source.dataset_source == (settings.source or workspace.source).kept_block]
    asked = kept_block[kept_block.question_text.fillna("").str.strip() != ""]
    source_pair_ids = frozenset(source.qa_id)
    if settings.sample.classes:
        # A trial run has no record of the classes that it left out.
        audited = pd.read_parquet(release / "audited" / "qa.parquet", columns=["qa_id"])
        source_pair_ids = frozenset(ledger[ledger.entity == "qa"].id) | frozenset(audited.qa_id)
    return CheckInput(
        settings=settings,
        images=pd.read_parquet(release / view / "images.parquet"),
        pairs=pairs,
        ledger=ledger if view == "final" else ledger[ledger.step < 5],
        source_pair_ids=source_pair_ids,
        source_question_mix=asked.question_category.value_counts(normalize=True),
        removed=pd.read_parquet(release / "removed_images_s5.parquet"),
        strong_matches=pd.read_parquet(release / "strong_pairs.parquet"),
    )
