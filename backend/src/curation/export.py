"""Step 6, part 1: write three views of the dataset to the release folder.

- `final`: the curated dataset.
- `audited`: only the certain errors of steps 1-3 are removed.
- `orig_split`: as `audited`, with the split that the source published.

Also writes the ledger, the settings and the strong matches that the checks read.
"""

import logging

import pandas as pd

from src.curation.workspace import Workspace
from src.file_write import write_text_atomically

logger = logging.getLogger(__name__)

IMAGE_COLUMNS = """
image_id content_hash pixel_hash phash crop_raw disease_raw category_raw crop disease category class_id severity
split orig_split split_group_id exact_dup_group_id group_size quarantine label_status label_suspect cl_issue
knn_issue self_conf quality_flags quality_bad badness low_res incomplete_qa crop_flag width height box typicality
typicality_pct too_typical vis_cluster n_qa removed_tier removed_reason
""".split()
PAIR_COLUMNS = """
qa_id image_id lang question answer answer_type question_category cognitive_level split orig_split q_mentions_label
""".split()


def run(workspace: Workspace) -> dict[str, dict[str, int]]:
    release = workspace.release_dir
    release.mkdir(parents=True, exist_ok=True)
    images = pd.read_parquet(workspace.out("images_s5.parquet"))
    pairs = pd.read_parquet(workspace.out("qa_s2.parquet"))
    audited = images[images.quarantine == ""]
    views = {
        "final": images[images.removed_tier == ""],
        "audited": audited,
        "orig_split": audited.assign(split=audited.orig_split),
    }
    counts = {}
    for name, view in views.items():
        view_images, view_pairs = build_view(view, pairs)
        (release / name).mkdir(exist_ok=True)
        view_images.to_parquet(release / name / "images.parquet", index=False)
        view_pairs.to_parquet(release / name / "qa.parquet", index=False)
        counts[name] = {"images": len(view_images), "qa": len(view_pairs)}
        logger.info("Export: %s has %d images and %d pairs", name, len(view_images), len(view_pairs))

    ledger = pd.concat([pd.read_parquet(workspace.out(f"ledger_s{step}.parquet")) for step in (1, 2, 5)])
    ledger.to_parquet(release / "ledger.parquet", index=False)
    removed = images.loc[images.removed_tier != "", ["image_id", "class_id", "split", "removed_tier", "n_qa"]]
    removed.to_parquet(release / "removed_images_s5.parquet", index=False)
    matches = pd.read_parquet(workspace.out("same_leaf_pairs.parquet"), columns=["a_id", "b_id", "inliers"])
    strong = matches[matches.inliers >= workspace.settings.selection.redundant_min_inliers]
    strong.to_parquet(release / "strong_pairs.parquet", index=False)
    write_text_atomically(release / "params.json", workspace.settings.model_dump_json(indent=2) + "\n")
    return counts


def build_view(images: pd.DataFrame, pairs: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Keep the pairs of these images, and give each pair the split of its image."""
    pairs = pairs[pairs.image_id.isin(set(images.image_id))].copy()
    pairs["split"] = pairs.image_id.map(images.set_index("image_id").split)
    counts = images.image_id.map(pairs.groupby("image_id").size()).fillna(0).astype(int)
    return images.assign(n_qa=counts)[IMAGE_COLUMNS], pairs[PAIR_COLUMNS]
