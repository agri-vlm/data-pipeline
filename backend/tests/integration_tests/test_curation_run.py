"""Run the curation steps that need no image model on a small source."""

import json

import numpy as np
import pandas as pd
import pytest
import yaml
from PIL import Image

from src.curation.__main__ import main
from tests.unit_tests.test_curation_rules import CONFIG_PATH

CLASSES = (("peas", "rust"), ("corn", "blight"))
IMAGES_PER_CLASS = 30


@pytest.fixture
def config_path(tmp_path):
    """Write a source of 60 images. Image 1 repeats the pixels of image 0."""
    config = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    config["curation"]["work_dir"] = "work"
    config["curation"]["source"] = {
        "name": "demo",
        "revision": "1",
        "kept_block": "kept",
        "excluded_blocks": ["excluded"],
    }
    config["curation"]["runtime"]["workers"] = 1
    image_dir = tmp_path / "work/raw/images"
    image_dir.mkdir(parents=True)
    random = np.random.default_rng(0)
    rows = []
    for number in range(len(CLASSES) * IMAGES_PER_CLASS):
        image_id = f"{number:03d}.png"
        pixels = np.random.default_rng(0 if number == 1 else number).integers(20, 255, (128, 128, 3), dtype=np.uint8)
        Image.fromarray(pixels).save(image_dir / image_id)
        crop, disease = CLASSES[number // IMAGES_PER_CLASS]
        for question in ("What crop is this?", f"What causes {disease}?", "How severe is it?"):
            rows.append({"image_id": image_id, "crop": crop, "disease": disease, "question_text": question})
    source = pd.DataFrame(rows).assign(answer="Answer", dataset_source="kept")
    source["question_category"] = ["id", "cause", "severity"] * (len(source) // 3)
    extra = source.iloc[[0, 0]].assign(question_text=["", "What?"], answer=["", "Other"])
    extra[["question_category", "dataset_source"]] = [["", "kept"], ["id", "excluded"]]
    source = pd.concat([source, extra], ignore_index=True)
    source["qa_id"] = [f"pair-{row}" for row in range(len(source))]
    source = source.assign(
        image_path="", category="disease", severity="MILD", answer_type=None, cognitive_level="recall"
    )
    data_dir = tmp_path / "work/raw/data"
    data_dir.mkdir()
    splits = random.choice(["train", "val", "test"], len(source))
    for split in ("train", "val", "test"):
        source[splits == split].to_parquet(data_dir / f"{split}.parquet", index=False)
    path = tmp_path / "pipeline.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


def write_scores(out):
    """Stand in for the two steps that need the image models."""
    images = pd.read_parquet(out / "images_s2.parquet")
    flags = dict.fromkeys(("label_suspect", "cl_issue", "knn_issue", "quality_bad", "low_res", "incomplete_qa"), False)
    images = images.assign(
        split_group_id=[f"G{row:06d}" for row in range(len(images))],
        group_size=1,
        label_status="scored",
        self_conf=0.5,
        quality_flags="",
        badness=0.0,
        typicality=1.0,
        typicality_pct=0.5,
        vis_cluster=0,
        **flags,
    )
    images.to_parquet(out / "images_s3.parquet", index=False)
    pd.DataFrame({"a_id": ["002.png"], "b_id": ["003.png"], "inliers": [40]}).to_parquet(
        out / "same_leaf_pairs.parquet", index=False
    )
    report = {
        "largest_group": 1,
        "consensus_flags": 0,
        "emb_sha256": {},
        "noise_test": {"flipped": 1, "recall_consensus": 1.0, "false_flag_rate_consensus": 0.0},
    }
    (out / "report_s3.json").write_text(json.dumps(report), encoding="utf-8")


def test_run_builds_a_checked_release(config_path):
    work = config_path.parent / "work"
    main(["clean", "deduplicate", "--config", str(config_path)])
    write_scores(work / "out")
    main(["split", "select", "export", "--config", str(config_path)])
    with pytest.raises(SystemExit, match="A check failed"):
        main(["check", "--skip-leakage", "--config", str(config_path)])
    main(["release", "--config", str(config_path)])

    release = work / "release"
    checks = json.loads((release / "gates_report.json").read_text(encoding="utf-8"))
    failed = [name for name, result in checks["final"].items() if result["pass"] is False]
    assert failed == ["same_leaf_leakage"]
    assert all(checks["self_test"].values())
    images = pd.read_parquet(release / "final/images.parquet")
    assert set(images.class_id) == {"pea|rust", "corn|blight"}
    assert set(images.split) == {"train", "val", "test"}
    assert "001.png" not in set(images.image_id)
    ledger = pd.read_parquet(release / "ledger.parquet")
    assert {"excluded_block", "empty_row", "exact_dup_image", "dup_image_qa_redundant"} <= set(ledger.reason)
    manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["gates_all_pass"] is False
    assert "final/qa.parquet" in manifest["files"]
    assert "do not publish" in (release / "DATASHEET.md").read_text(encoding="utf-8")


def test_run_names_an_unknown_source_block(config_path):
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    config["curation"]["source"]["excluded_blocks"] = []
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    with pytest.raises(SystemExit, match="unknown block: excluded"):
        main(["clean", "--config", str(config_path)])
