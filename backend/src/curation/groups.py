"""Join same-leaf matches into groups. The groups keep photos of one leaf in one split."""

from typing import Any

import numpy as np
import pandas as pd

from src.curation.workspace import CurationError


class UnionFind:
    """Disjoint sets of row numbers. The smallest number represents its set."""

    def __init__(self, size: int) -> None:
        self._parents = np.arange(size)

    def find(self, item: int) -> int:
        parents = self._parents
        root = item
        while parents[root] != root:
            root = parents[root]
        while parents[item] != root:
            parents[item], item = root, parents[item]
        return int(root)

    def union(self, first: int, second: int) -> None:
        first_root, second_root = self.find(first), self.find(second)
        if first_root != second_root:
            self._parents[max(first_root, second_root)] = min(first_root, second_root)


def group_same_leaf(
    images: pd.DataFrame, matches: pd.DataFrame, min_inliers: int
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Add `split_group_id` and `group_size`, and quarantine matched images whose labels disagree.

    A group can chain over several leaves. Use it to assign splits, never to delete images.

    Args:
        images: The images of step 2, in the row order that `matches` refers to.
        matches: Scored pairs with the row numbers `a` and `b`, the IDs `a_id` and `b_id`, and `inliers`.
        min_inliers: The lowest number of matching keypoints that joins two images.
    """
    images = images.reset_index(drop=True)
    if not (images.image_id.values[matches.a] == matches.a_id.values).all():
        raise CurationError("same_leaf_pairs.parquet does not belong to images_s2.parquet")
    edges = matches[matches.inliers >= min_inliers]
    first, second = edges.a.values, edges.b.values
    sets = UnionFind(len(images))
    for a, b in zip(first, second, strict=True):
        sets.union(a, b)
    roots = pd.Series([sets.find(row) for row in range(len(images))], index=images.index)
    sizes = roots.value_counts()
    images["split_group_id"] = [f"G{root:06d}" for root in roots]
    images["group_size"] = roots.map(sizes)

    classes = images.class_id.values
    disagrees = classes[first] != classes[second]
    conflict = np.zeros(len(images), dtype=bool)
    conflict[first[disagrees]] = True
    conflict[second[disagrees]] = True
    newly_held = conflict & (images.quarantine == "")
    images.loc[newly_held, "quarantine"] = "same_leaf_label_conflict"
    return images, {
        "same_leaf_group_inliers": min_inliers,
        "same_leaf_edges": len(edges),
        "groups_multi": int((sizes > 1).sum()),
        "images_in_multi_groups": int((images.group_size > 1).sum()),
        "largest_group": int(sizes.max()),
        "group_size_top10": sizes.head(10).tolist(),
        "groups_crossing_orig_split": int((images.groupby("split_group_id").orig_split.nunique() > 1).sum()),
        "same_leaf_label_conflict_images": int(newly_held.sum()),
    }
