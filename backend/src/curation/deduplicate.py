"""Step 2: read each image, cut black borders, hash it, and merge exact duplicates.

Also measures sharpness, brightness and saturation, so that step 3 does not decode the images again.
Reads the outputs of step 1 and `raw/images/`.
Writes `images_s2.parquet`, `qa_s2.parquet`, `ledger_s2.parquet` and `report_s2.json`.
"""

import hashlib
import io
import logging
from functools import partial
from multiprocessing import Pool
from pathlib import Path
from typing import Any

import imagehash
import numpy as np
import pandas as pd
from PIL import Image, ImageOps

from src.curation.settings import DeduplicationSettings
from src.curation.workspace import CurationError, Workspace, build_ledger

logger = logging.getLogger(__name__)

Box = tuple[int, int, int, int]


def run(workspace: Workspace) -> dict[str, Any]:
    settings = workspace.settings.deduplication
    report: dict[str, Any] = {}
    images = pd.read_parquet(workspace.out("images_s1.parquet"))
    pairs = pd.read_parquet(workspace.out("qa_s1.parquet"))
    measure = partial(measure_image, image_dir=workspace.image_dir, settings=settings)
    with Pool(workspace.workers) as pool:
        measured = pd.DataFrame(pool.imap(measure, images.image_id.tolist(), chunksize=64))
    report["image_status"] = measured.status.value_counts().to_dict()
    images = images.merge(measured, on="image_id", how="left")

    unreadable = images[images.status != "ok"]
    lost_pairs = pairs[pairs.image_id.isin(set(unreadable.image_id))]
    ledger = [
        build_ledger("image", unreadable.image_id, 2, "removed", "image_" + unreadable.status.astype(str)),
        build_ledger("qa", lost_pairs.qa_id, 2, "removed", "image_unreadable"),
    ]
    images = images[images.status == "ok"].drop(columns=["status"]).copy()
    pairs = pairs[~pairs.image_id.isin(set(unreadable.image_id))].copy()

    images, pairs, merge_ledger = merge_exact_duplicates(images, pairs, settings.max_pairs_per_image, report)
    if not pairs.image_id.isin(set(images.image_id)).all():
        raise CurationError("A QA pair lost its image during deduplication")
    report["out_images"] = len(images)
    report["out_qa"] = len(pairs)
    report["crop_flags"] = images.crop_flag.value_counts().to_dict()
    report["cropped_images"] = int((images.width * images.height < images.orig_w * images.orig_h).sum())

    images.to_parquet(workspace.out("images_s2.parquet"), index=False)
    pairs.to_parquet(workspace.out("qa_s2.parquet"), index=False)
    workspace.write_ledger([*ledger, *merge_ledger], 2)
    workspace.write_report(report, "report_s2.json")
    logger.info("Deduplicate: %d images, %d pairs", len(images), len(pairs))
    return report


def find_content_box(pixels: np.ndarray, settings: DeduplicationSettings) -> tuple[Box, str]:
    """Find the box without the border strips in which every pixel is almost black.

    Returns:
        The box as left, top, right, bottom, and a flag. The flag is empty for a normal image.
    """
    height, width = pixels.shape[:2]
    full = (0, 0, width, height)
    rows = pixels.max(axis=(1, 2)) > settings.border_max_value
    columns = pixels.max(axis=(0, 2)) > settings.border_max_value
    if not rows.any() or not columns.any():
        return full, "all_black"
    top, bottom = int(np.argmax(rows)), int(height - np.argmax(rows[::-1]))
    left, right = int(np.argmax(columns)), int(width - np.argmax(columns[::-1]))
    if min(bottom - top, right - left) < settings.min_crop_side:
        return full, "crop_too_small"
    if (bottom - top) * (right - left) < (1 - settings.max_crop_share) * height * width:
        # The source padded a small image to a large black canvas. The cut stays, with a flag.
        return (left, top, right, bottom), "heavy_padding"
    return (left, top, right, bottom), ""


def measure_image(image_id: str, image_dir: Path, settings: DeduplicationSettings) -> dict[str, Any]:
    """Hash one image and measure its quality. `status` is `ok`, `missing` or `corrupt`."""
    try:
        content = (image_dir / image_id).read_bytes()
    except OSError:
        return {"image_id": image_id, "status": "missing"}
    content_hash = hashlib.sha256(content).hexdigest()
    try:
        image = Image.open(io.BytesIO(content))
        image.load()
        pixels = np.asarray(ImageOps.exif_transpose(image).convert("RGB"))
    except Exception:  # Pillow raises many types for a damaged file.
        return {"image_id": image_id, "content_hash": content_hash, "status": "corrupt"}
    (left, top, right, bottom), flag = find_content_box(pixels, settings)
    cropped = pixels[top:bottom, left:right]
    cropped_image = Image.fromarray(cropped)
    thumbnail = cropped_image.copy()
    thumbnail.thumbnail((512, 512))
    hsv = np.asarray(thumbnail.convert("HSV"), dtype=np.float32)
    return {
        "image_id": image_id,
        "content_hash": content_hash,
        "status": "ok",
        "orig_w": pixels.shape[1],
        "orig_h": pixels.shape[0],
        "box": [left, top, right, bottom],
        "crop_flag": flag,
        "width": cropped.shape[1],
        "height": cropped.shape[0],
        "pixel_hash": hashlib.sha1(cropped.tobytes() + str(cropped.shape).encode()).hexdigest(),
        "phash": str(imagehash.phash(cropped_image)),
        "sharpness": _measure_sharpness(np.asarray(thumbnail.convert("L"), dtype=np.float32)),
        "brightness": float(hsv[..., 2].mean()),
        "saturation": float(hsv[..., 1].mean()),
    }


def merge_exact_duplicates(
    images: pd.DataFrame, pairs: pd.DataFrame, max_pairs: int, report: dict[str, Any]
) -> tuple[pd.DataFrame, pd.DataFrame, list[pd.DataFrame]]:
    """Merge images with identical pixels onto one image. Quarantine a group whose labels disagree.

    Returns:
        The images, the QA pairs, and the ledger of what was merged or dropped.
    """
    images = images.copy()
    images["exact_dup_group_id"] = None
    images["quarantine"] = ""
    sizes = images.groupby("pixel_hash").image_id.transform("size")
    repeated = images[sizes > 1].copy()
    group_ids = {value: f"E{index:06d}" for index, value in enumerate(sorted(repeated.pixel_hash.unique()))}
    images.loc[sizes > 1, "exact_dup_group_id"] = images.loc[sizes > 1, "pixel_hash"].map(group_ids)
    report["exact_dup_groups"] = len(group_ids)
    report["exact_dup_images"] = len(repeated)

    labels = repeated.groupby("pixel_hash").class_id.nunique()
    conflicts = set(labels[labels > 1].index)
    in_conflict = images.pixel_hash.isin(conflicts)
    images.loc[in_conflict, "quarantine"] = "exact_dup_label_conflict"
    report["exact_dup_label_conflict_groups"] = len(conflicts)
    report["exact_dup_label_conflict_images"] = int(in_conflict.sum())

    # The image with the most QA pairs represents its group.
    mergeable = repeated[~repeated.pixel_hash.isin(conflicts)].sort_values(
        ["pixel_hash", "n_qa", "image_id"], ascending=[True, False, True]
    )
    merged: dict[str, str] = {}
    moved: dict[str, str] = {}
    redundant: list[str] = []
    pairs_by_image = pairs.groupby("image_id")
    for _, group in mergeable.groupby("pixel_hash", sort=False):
        kept, *others = group.image_id
        questions = set(pairs_by_image.get_group(kept).question.str.lower())
        count = len(questions)
        for other in others:
            merged[other] = kept
            for qa_id, question in pairs_by_image.get_group(other)[["qa_id", "question"]].itertuples(index=False):
                if question.lower() not in questions and count < max_pairs:
                    moved[qa_id] = kept
                    questions.add(question.lower())
                    count += 1
                else:
                    redundant.append(qa_id)
    ledger = [
        build_ledger("image", merged, 2, "removed", "exact_dup_image", merged_into=list(merged.values())),
        build_ledger("qa", moved, 2, "moved", "merged_to_canonical", "move", list(moved.values())),
        build_ledger("qa", redundant, 2, "removed", "dup_image_qa_redundant"),
    ]
    report["dup_images_merged"] = len(merged)
    report["qa_moved_to_canonical"] = len(moved)
    report["qa_redundant_removed"] = len(redundant)

    image_ids = [moved.get(*ids) for ids in zip(pairs.qa_id, pairs.image_id, strict=True)]
    pairs = pairs.assign(image_id=image_ids)
    pairs = pairs[~pairs.qa_id.isin(set(redundant))].copy()
    images = images[~images.image_id.isin(set(merged))].copy()
    images["n_qa_orig"] = images.n_qa
    images["n_qa"] = images.image_id.map(pairs.groupby("image_id").size()).fillna(0).astype(int)
    return images, pairs, ledger


def _measure_sharpness(gray: np.ndarray) -> float:
    """Return the log variance of the Laplacian."""
    if min(gray.shape) < 3:
        return float("nan")
    laplacian = -4 * gray[1:-1, 1:-1] + gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:]
    return float(np.log1p(laplacian.var()))
