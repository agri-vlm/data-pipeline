"""Step 4: assign whole same-leaf groups to train, val and test (70/10/20), before the selection.

Each group counts as one unit, because the selection keeps few images of a large group.
Reads `images_s3.parquet` and `qa_s2.parquet`. Writes `images_s4.parquet` and `report_s4.json`.
"""

import logging
from typing import Any

import numpy as np
import pandas as pd
from sklearn.model_selection import StratifiedKFold

from src.curation.workspace import CurationError, Workspace

logger = logging.getLogger(__name__)

# Ten folds of groups: two for test, one for val and seven for train.
FOLD_COUNT, TEST_FOLDS, TEST_SHARE = 10, 2, 0.2


def run(workspace: Workspace) -> dict[str, Any]:
    settings = workspace.settings
    images = pd.read_parquet(workspace.out("images_s3.parquet"))
    pairs = pd.read_parquet(workspace.out("qa_s2.parquet"), columns=["qa_id", "image_id"])
    images, groups = assign_splits(images, settings.split.min_groups, settings.seed)
    pair_splits = pairs.image_id.map(images.set_index("image_id").split)

    train_only = images.split_reason == "small_class"
    table = pd.crosstab(groups.class_id, groups.split)
    test_counts = table["test"] if "test" in table else pd.Series(0, index=table.index)
    stratified = ~table.index.isin(set(images.class_id[train_only]))
    deviations = (test_counts / table.sum(axis=1))[stratified] - TEST_SHARE
    without_test = sorted(table.index[test_counts == 0])
    report = {
        "classes_train_only": sorted(images.class_id[train_only].unique()),
        "groups_by_split": groups.split.value_counts(normalize=True).round(4).to_dict(),
        "images_by_split": images.split.value_counts(normalize=True).round(4).to_dict(),
        "qa_by_split": pair_splits.value_counts(normalize=True).round(4).to_dict(),
        "classes_without_test": len(without_test),
        "classes_without_test_list": without_test,
        "max_class_test_dev_pp": round(float(deviations.abs().max() * 100), 1) if len(deviations) else 0.0,
    }
    images.to_parquet(workspace.out("images_s4.parquet"), index=False)
    workspace.write_report(report, "report_s4.json")
    logger.info("Split: images %s", report["images_by_split"])
    return report


def assign_splits(images: pd.DataFrame, min_groups: int, seed: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Add `split` and `split_reason`. A class with fewer than `min_groups` groups goes to train.

    Returns:
        The images, and one row for each group with its majority class and its split.
    """
    groups = (
        images.groupby("split_group_id")
        .class_id.agg(lambda classes: classes.value_counts().index[0])
        .rename("class_id")
        .reset_index()
    )
    counts = groups.class_id.value_counts()
    small = set(counts[counts < min_groups].index)
    groups["split"] = "train"
    rest = groups[~groups.class_id.isin(small)]
    if len(rest):
        fold_of_group = np.empty(len(rest), dtype=int)
        folds = StratifiedKFold(n_splits=FOLD_COUNT, shuffle=True, random_state=seed)
        for number, (_, members) in enumerate(folds.split(np.zeros(len(rest)), rest.class_id.values)):
            fold_of_group[members] = number
        groups.loc[rest.index, "split"] = np.where(
            fold_of_group < TEST_FOLDS, "test", np.where(fold_of_group == TEST_FOLDS, "val", "train")
        )
    images = images.copy()
    images["split"] = images.split_group_id.map(groups.set_index("split_group_id").split)
    images["split_reason"] = np.where(images.class_id.isin(small), "small_class", "stratified_group_units")
    if images.split.isna().any():
        raise CurationError("An image has no split")
    return images, groups
