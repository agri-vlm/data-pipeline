"""Step 5: remove images by fixed rules. There is no target number of QA pairs.

- T1, almost certain error: quarantined, or the label is suspected by both methods. Removed from every split.
- T2, low quality: bad or small image, or incomplete QA generation. Removed from every split.
- T3, redundant: matches a better image of the same class and split directly. The same-leaf groups are not
  used here, because a group can chain over several leaves.
- T4, too typical: only gets the flag `too_typical`.

Reads `images_s4.parquet`, `qa_s2.parquet` and `same_leaf_pairs.parquet`.
Writes `images_s5.parquet`, `ledger_s5.parquet` and `report_s5.json`.
"""

import logging
from collections import defaultdict
from typing import Any

import numpy as np
import pandas as pd

from src.curation.workspace import Workspace, build_ledger, measure_balance

logger = logging.getLogger(__name__)


def run(workspace: Workspace) -> dict[str, Any]:
    settings = workspace.settings.selection
    images = pd.read_parquet(workspace.out("images_s4.parquet"))
    pairs = pd.read_parquet(workspace.out("qa_s2.parquet"))
    matches = pd.read_parquet(workspace.out("same_leaf_pairs.parquet"), columns=["a_id", "b_id", "inliers"])
    images = select_images(images, matches, settings.redundant_min_inliers)
    images["too_typical"] = images.typicality_pct > settings.typical_percentile

    ledger = []
    for tier in ("T1", "T2", "T3"):
        removed = images[images.removed_tier == tier]
        ledger.append(build_ledger("image", removed.image_id, 5, tier, removed.removed_reason))
        lost_pairs = pairs[pairs.image_id.isin(set(removed.image_id))]
        ledger.append(build_ledger("qa", lost_pairs.qa_id, 5, tier, f"image_removed_{tier}"))
    report = _build_report(images, pairs, settings.class_loss_warning)
    images.to_parquet(workspace.out("images_s5.parquet"), index=False)
    workspace.write_ledger(ledger, 5)
    workspace.write_report(report, "report_s5.json")
    logger.info("Select: %d pairs on %d images", report["final_qa"], report["final_images"])
    return report


def select_images(images: pd.DataFrame, matches: pd.DataFrame, redundant_min_inliers: int) -> pd.DataFrame:
    """Add `removed_tier` and `removed_reason`. Both are empty for a kept image."""
    images = images.copy()
    images["removed_tier"] = ""
    images["removed_reason"] = ""

    quarantined = images.quarantine != ""
    certain = quarantined | images.label_suspect.fillna(False).astype(bool)
    images.loc[certain, "removed_tier"] = "T1"
    images.loc[certain, "removed_reason"] = np.where(quarantined, images.quarantine, "label_suspect_consensus")[certain]

    poor = (images.quality_bad | images.low_res | images.incomplete_qa) & (images.removed_tier == "")
    reasons = np.where(images.low_res, "low_res", np.where(images.incomplete_qa, "incomplete_qa", "quality_bad"))
    images.loc[poor, "removed_tier"] = "T2"
    images.loc[poor, "removed_reason"] = reasons[poor]

    alive = images[images.removed_tier == ""]
    redundant = images.image_id.isin(_find_redundant(images, alive, matches, redundant_min_inliers))
    images.loc[redundant, "removed_tier"] = "T3"
    images.loc[redundant, "removed_reason"] = "same_leaf_direct_match"
    return images


def _find_redundant(images: pd.DataFrame, alive: pd.DataFrame, matches: pd.DataFrame, min_inliers: int) -> set[str]:
    """Visit the best image first, and drop each image that matches a kept image directly."""
    places = dict(zip(images.image_id, zip(images.split, images.class_id, strict=True), strict=True))
    strong = matches[matches.inliers >= min_inliers]
    neighbours = defaultdict(list)
    for first, second in zip(strong.a_id, strong.b_id, strict=True):
        if first in places and places[first] == places.get(second):
            neighbours[first].append(second)
            neighbours[second].append(first)
    ranked = alive.assign(rank=-alive.badness + alive.self_conf.fillna(0.5)).sort_values(
        ["rank", "image_id"], ascending=[False, True]
    )
    kept: set[str] = set()
    for image_id in ranked.image_id:
        if kept.isdisjoint(neighbours[image_id]):
            kept.add(image_id)
    return set(alive.image_id) - kept


def _build_report(images: pd.DataFrame, pairs: pd.DataFrame, class_loss_warning: float) -> dict[str, Any]:
    kept = images[images.removed_tier == ""]
    class_sizes = images.class_id.value_counts()

    def count_by_class(rows: pd.DataFrame) -> pd.Series:
        return rows.class_id.value_counts().reindex(class_sizes.index).fillna(0)

    lost_share = count_by_class(images[images.removed_tier.isin(["T1", "T2"])]) / class_sizes
    kept_counts, test_counts = count_by_class(kept), count_by_class(kept[kept.split == "test"])
    mix_before = pairs.question_category.value_counts(normalize=True)
    kept_pairs = pairs[pairs.image_id.isin(set(kept.image_id))]
    mix_after = kept_pairs.question_category.value_counts(normalize=True).reindex(mix_before.index).fillna(0)
    shift = (mix_after - mix_before) * 100
    return {
        "start_qa": int(images.n_qa.sum()),
        "start_images": len(images),
        "balance_before": measure_balance(images.groupby("class_id").n_qa.sum()),
        "removed_by_tier": images.removed_tier.replace("", "kept").value_counts().to_dict(),
        "T3_removed_by_split": images[images.removed_tier == "T3"].split.value_counts().to_dict(),
        "T4_flagged_alive": int(kept.too_typical.sum()),
        "classes_T1T2_over_warn": lost_share[lost_share > class_loss_warning].round(3).to_dict(),
        "classes_emptied": sorted(kept_counts[kept_counts == 0].index),
        "classes_without_test_after": sorted(test_counts[(test_counts == 0) & (kept_counts > 0)].index),
        "final_qa": int(kept.n_qa.sum()),
        "final_images": len(kept),
        "balance_after": measure_balance(kept.groupby("class_id").n_qa.sum()),
        "qcat_max_shift_pp": round(float(shift.abs().max()), 2),
        "qcat_shift_pp": shift.round(2).to_dict(),
        "final_split_images": kept.split.value_counts().to_dict(),
        "final_split_qa": kept.groupby("split").n_qa.sum().to_dict(),
    }
