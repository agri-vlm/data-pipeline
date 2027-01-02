"""Step 7: write the class table, the datasheet and the SHA-256 manifest, and pack the release folder.

The release holds annotations, image IDs and hashes. It never holds images, because their licences differ.
A build with a failed check is still packed, and its manifest and datasheet say that it failed.
"""

import json
import logging
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from src.curation.workspace import SPLITS, Workspace, measure_balance, write_json
from src.file_write import write_text_atomically
from src.identifiers import sha256_file

logger = logging.getLogger(__name__)

VIEWS = ("final", "audited", "orig_split")
STEP_REPORTS = tuple(f"report_s{step}.json" for step in range(1, 6))


def run(workspace: Workspace) -> Path:
    """Return the path of the ZIP file."""
    release = workspace.release_dir
    checks = _read_json(release / "gates_report.json")
    for name in STEP_REPORTS:
        shutil.copy(workspace.out(name), release / name)
    shutil.copy(workspace.out("images_s5.parquet"), release / "image_scores.parquet")
    scores = pd.read_parquet(release / "image_scores.parquet")
    final = pd.read_parquet(release / "final" / "images.parquet")
    _build_class_table(scores, final).to_csv(release / "class_balance.csv")

    reports = [_read_json(release / name) for name in STEP_REPORTS]
    views = {name: _describe_view(release / name) for name in VIEWS}
    write_text_atomically(release / "DATASHEET.md", _build_datasheet(workspace, views, reports, checks))
    files = sorted(path for path in release.rglob("*") if path.is_file() and path.name != "manifest.json")
    manifest = {
        "version": workspace.settings.version,
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": workspace.source.model_dump(),
        "models": workspace.settings.models.model_dump(),
        "embeddings_sha256": reports[2]["emb_sha256"],
        "seed": workspace.settings.seed,
        "gates_all_pass": checks["all_pass"],
        "views": views,
        "noise_test": reports[2]["noise_test"],
        "files": {path.relative_to(release).as_posix(): sha256_file(path) for path in files},
    }
    write_json(release / "manifest.json", manifest)
    name = workspace.settings.work_dir / f"{workspace.settings.version}_release"
    archive = Path(shutil.make_archive(str(name), "zip", release))
    if not checks["all_pass"]:
        logger.error("Release: a check failed. Do not publish %s", archive)
    logger.info("Release: wrote %s", archive)
    return archive


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _build_class_table(scores: pd.DataFrame, final: pd.DataFrame) -> pd.DataFrame:
    before = scores.groupby("class_id").n_qa.sum()
    after = final.groupby("class_id").n_qa.sum().reindex(before.index).fillna(0).astype(int)
    table = pd.DataFrame({"qa_before": before, "qa_after": after})
    table["share_before"] = (before / before.sum()).round(5)
    table["share_after"] = (after / after.sum()).round(5)
    table["kept_frac"] = (after / before).round(3)
    for split in SPLITS:
        counts = final[final.split == split].class_id.value_counts()
        table[f"img_{split}"] = counts.reindex(table.index).fillna(0).astype(int)
    return table.sort_values("qa_before", ascending=False)


def _describe_view(directory: Path) -> dict[str, Any]:
    images = pd.read_parquet(directory / "images.parquet")
    pairs = pd.read_parquet(directory / "qa.parquet", columns=["split"])
    return {
        "images": len(images),
        "qa": len(pairs),
        "qa_by_split": pairs.split.value_counts().to_dict(),
        "images_by_split": images.split.value_counts().to_dict(),
        "classes": int(images.class_id.nunique()),
        "balance": measure_balance(images.groupby("class_id").n_qa.sum()),
    }


def _build_datasheet(
    workspace: Workspace, views: dict[str, Any], reports: list[dict[str, Any]], checks: dict[str, Any]
) -> str:
    settings, source = workspace.settings, workspace.source
    clean, duplicates, scores, _, selection = reports
    final, noise = views["final"], scores["noise_test"]
    linking = settings.linking
    no_test = selection["classes_without_test_after"]
    return f"""# Datasheet: {settings.version}

- Source: `{source.name}` at `{source.revision}`, block `{source.kept_block}`.
- Dataset (`final`): {final["qa"]:,} QA pairs, {final["images"]:,} images, {final["classes"]} crop and disease classes.
- Images by split: {final["images_by_split"]}. Pairs by split: {final["qa_by_split"]}.
- Automated checks: {"all passed" if checks["all_pass"] else "AT LEAST ONE FAILED, do not publish"}.

## Steps

1. Dropped {clean["empty_rows"]:,} empty rows and {clean["images_no_qa_left"]:,} images without a question.
2. Mapped {clean["classes_raw"]} label spellings to {clean["classes_canonical"]} classes.
3. Merged {duplicates["dup_images_merged"]:,} exact duplicate images.
4. Grouped same-leaf images at {linking.group_min_inliers} matching keypoints. The largest group has \
{scores["largest_group"]:,} images. A group can chain over several leaves, so it only assigns splits.
5. Suspected {scores["consensus_flags"]:,} labels. On {noise["flipped"]:,} planted errors the recall is \
{noise["recall_consensus"]} and the false flag rate is {noise["false_flag_rate_consensus"]}.
6. Removed images by tier: {selection["removed_by_tier"]}.

## Same-leaf leakage

{checks["final"]["same_leaf_leakage"]["detail"]}.
This is a measurement on a sample with an automated detector. It is not a guarantee for the full test split.

## Limits

- No plant pathologist confirmed the labels, and nobody checked the knowledge base of the source.
- The label, quality and typicality scores come from models and can carry their bias.
- {clean["q_mentions_label_share"]:.0%} of the questions contain the label. The column `q_mentions_label` marks them.
- {len(no_test)} classes have no test image: {", ".join(no_test) or "none"}.
- {len(selection["classes_emptied"])} classes lost all images: {", ".join(selection["classes_emptied"]) or "none"}.
- The release holds no images. Each image keeps the licence of its source.
"""
