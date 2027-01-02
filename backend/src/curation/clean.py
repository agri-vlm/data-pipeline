"""Step 1: check the structure, drop broken or repeated rows, and normalize the labels.

Reads `raw/data/{train,val,test}.parquet`.
Writes `qa_s1.parquet`, `images_s1.parquet`, `ledger_s1.parquet` and `report_s1.json`.
"""

import logging
import re
from collections.abc import Iterable
from typing import Any

import numpy as np
import pandas as pd

from src.curation.workspace import SPLITS, CurationError, Workspace, build_class_id, build_ledger

logger = logging.getLogger(__name__)

SOURCE_COLUMNS = (
    "qa_id",
    "image_id",
    "image_path",
    "crop",
    "disease",
    "category",
    "severity",
    "question_text",
    "answer",
    "answer_type",
    "question_category",
    "cognitive_level",
    "dataset_source",
)
TEXT_COLUMNS = ("question_text", "answer", "question_category", "cognitive_level", "answer_type")
SEVERITY_WORDS = ("mild", "moderate", "severe")


def run(workspace: Workspace) -> dict[str, Any]:
    settings, source = workspace.settings, workspace.source
    report: dict[str, Any] = {}
    rows = _load_source(workspace)
    if missing := sorted(set(SOURCE_COLUMNS) - set(rows.columns)):
        raise CurationError(f"The source has no column {', '.join(missing)}")
    report["input_rows"] = len(rows)
    report["input_by_source"] = rows.dataset_source.value_counts().to_dict()
    if unknown := set(rows.dataset_source) - {source.kept_block, *source.excluded_blocks}:
        raise CurationError(f"The source has an unknown block: {', '.join(sorted(map(str, unknown)))}")
    if not rows.qa_id.is_unique:
        raise CurationError("The source has a repeated qa_id")

    ledger = []
    excluded = rows[rows.dataset_source.isin(source.excluded_blocks)]
    rows = rows[rows.dataset_source == source.kept_block].copy()
    source_images = set(rows.image_id)
    if settings.sample.classes:
        rows, report["sample_mode"] = _take_sample(rows, workspace)
        source_images = set(rows.image_id)
    else:
        ledger.append(build_ledger("qa", excluded.qa_id, 1, "removed", "excluded_block"))
    report["excluded_block_qa"] = len(excluded)
    report["excluded_block_images"] = int(excluded.image_id.nunique())

    for column in TEXT_COLUMNS:
        rows[column] = rows[column].fillna("").astype(str).str.strip()

    empty = (rows.question_text == "") & (rows.answer == "") & (rows.question_category == "")
    ledger.append(build_ledger("qa", rows.qa_id[empty], 1, "removed", "empty_row"))
    report["empty_rows"] = int(empty.sum())
    rows = rows[~empty]

    partial = (rows.question_text == "") | (rows.answer == "")
    ledger.append(build_ledger("qa", rows.qa_id[partial], 1, "removed", "partial_empty_row"))
    report["partial_empty_rows"] = int(partial.sum())
    rows = rows[~partial]

    first_id = rows.groupby(["image_id", "question_text", "answer"]).qa_id.transform("first")
    repeated = rows.qa_id != first_id
    ledger.append(
        build_ledger("qa", rows.qa_id[repeated], 1, "removed", "exact_dup_row", merged_into=first_id[repeated].tolist())
    )
    report["exact_dup_rows"] = int(repeated.sum())
    rows = rows[~repeated].copy()
    report["same_image_question_diff_answer"] = int(rows.duplicated(["image_id", "question_text"]).sum())

    images = _build_images(rows, report)
    lost = sorted(source_images - set(images.image_id))
    ledger.append(build_ledger("image", lost, 1, "removed", "no_qa_left"))
    report["images_no_qa_left"] = len(lost)

    maps = settings.label_maps
    images["crop"] = images.crop_raw.replace(maps.crop)
    images["disease"] = images.disease_raw.replace(maps.disease)
    images["category"] = images.category_raw.replace(maps.category)
    images["class_id"] = build_class_id(images.crop, images.disease)
    report["classes_raw"] = int(build_class_id(images.crop_raw, images.disease_raw).nunique())
    report["classes_canonical"] = int(images.class_id.nunique())
    report["glossary"] = maps.model_dump()

    pairs = _build_pairs(rows, images)
    report["q_mentions_label_share"] = round(float(pairs.q_mentions_label.mean()), 4)
    report["answer_type_counts"] = rows.answer_type.value_counts().to_dict()
    report["out_qa"] = len(pairs)
    report["out_images"] = len(images)
    report["question_category_share"] = pairs.question_category.value_counts(normalize=True).round(4).to_dict()

    pairs.to_parquet(workspace.out("qa_s1.parquet"), index=False)
    images.to_parquet(workspace.out("images_s1.parquet"), index=False)
    report["ledger_rows"] = len(workspace.write_ledger(ledger, 1))
    workspace.write_report(report, "report_s1.json")
    logger.info("Clean: %d pairs, %d images, %d classes", len(pairs), len(images), images.class_id.nunique())
    return report


def mentions_label(question: str, names: Iterable[str]) -> bool:
    """Tell if a lowercase question contains one of the names as a whole word."""
    known = sorted({name for name in names if name and name != "unknown"}, key=len, reverse=True)
    if not known:
        return False
    return re.search(r"\b(" + "|".join(re.escape(name) for name in known) + r")\b", question) is not None


def _load_source(workspace: Workspace) -> pd.DataFrame:
    frames = [pd.read_parquet(workspace.raw_data_dir / f"{split}.parquet").assign(orig_split=split) for split in SPLITS]
    return pd.concat(frames, ignore_index=True)


def _take_sample(rows: pd.DataFrame, workspace: Workspace) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Keep a few large classes and three small classes for a trial run."""
    sample = workspace.settings.sample
    random = np.random.default_rng(workspace.settings.seed)
    class_of_image = rows.assign(class_id=build_class_id(rows.crop, rows.disease)).groupby("image_id").class_id.first()
    sizes = class_of_image.value_counts()
    large = list(sizes.index[: max(sample.classes - 3, 0)])
    small = list(sizes[(sizes >= 3) & (sizes <= 12)].index[:3])
    kept: list[str] = []
    for class_id in large + small:
        candidates = class_of_image[class_of_image == class_id].index.values
        kept += list(random.choice(candidates, min(len(candidates), sample.images_per_class), replace=False))
    chosen = rows[rows.image_id.isin(set(kept))].copy()
    return chosen, {"classes": large + small, "images": int(chosen.image_id.nunique())}


def _build_images(rows: pd.DataFrame, report: dict[str, Any]) -> pd.DataFrame:
    images = rows.groupby("image_id").agg(
        crop_raw=("crop", "first"),
        disease_raw=("disease", "first"),
        category_raw=("category", "first"),
        severity=("severity", "first"),
        orig_split=("orig_split", "first"),
        n_qa=("qa_id", "size"),
        n_crop=("crop", "nunique"),
        n_disease=("disease", "nunique"),
        n_category=("category", "nunique"),
        n_split=("orig_split", "nunique"),
    )
    images["label_inconsistent"] = (images.n_crop > 1) | (images.n_disease > 1) | (images.n_category > 1)
    report["images_label_inconsistent"] = int(images.label_inconsistent.sum())
    report["images_in_two_orig_splits"] = int((images.n_split > 1).sum())
    return images.drop(columns=["n_crop", "n_disease", "n_category", "n_split"]).reset_index()


def _build_pairs(rows: pd.DataFrame, images: pd.DataFrame) -> pd.DataFrame:
    columns = ["qa_id", "image_id", "question_text", "answer", "answer_type", "question_category"]
    pairs = rows[[*columns, "cognitive_level", "orig_split"]].rename(columns={"question_text": "question"}).copy()
    pairs["lang"] = "en"
    labels = images.set_index("image_id")[["crop_raw", "disease_raw", "crop", "disease"]].reindex(pairs.image_id)
    pairs["q_mentions_label"] = [
        mentions_label(question, [*(name.lower() for name in names), *SEVERITY_WORDS])
        for question, names in zip(pairs.question.str.lower(), labels.values, strict=True)
    ]
    return pairs
