from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.app_config import load_pipeline_config
from src.curation.checks import CHECKS, CheckInput, find_planted_errors
from src.curation.clean import mentions_label
from src.curation.deduplicate import find_content_box, merge_exact_duplicates
from src.curation.groups import group_same_leaf
from src.curation.selection import select_images
from src.curation.settings import LinkingSettings
from src.curation.signals import score_quality, vote_by_neighbours
from src.curation.split import assign_splits
from src.curation.workspace import CurationError, Workspace, build_ledger

CONFIG_PATH = Path(__file__).parents[2] / "configs" / "default.yaml"


@pytest.fixture(scope="module")
def settings():
    return load_pipeline_config(CONFIG_PATH).curation


def build_images(count: int, **columns) -> pd.DataFrame:
    defaults = {
        "image_id": [f"image-{row}" for row in range(count)],
        "class_id": "corn|rust",
        "orig_split": "train",
        "split": "train",
        "quarantine": "",
        "label_suspect": False,
        "quality_bad": False,
        "low_res": False,
        "incomplete_qa": False,
        "badness": 0.0,
        "self_conf": 0.5,
    }
    return pd.DataFrame(defaults | columns, index=range(count))


def build_matches(*rows: tuple[int, int, int]) -> pd.DataFrame:
    matches = pd.DataFrame(rows, columns=["a", "b", "inliers"])
    return matches.assign(a_id="image-" + matches.a.astype(str), b_id="image-" + matches.b.astype(str))


def test_default_config_resolves_paths_and_names_no_source(settings):
    assert settings.source is None
    assert settings.work_dir == CONFIG_PATH.parent / "../data/curation"
    with pytest.raises(CurationError, match="curation.source"):
        _ = Workspace(settings).source


def test_grouping_threshold_cannot_be_above_the_leakage_threshold(settings):
    values = settings.linking.model_dump() | {"group_min_inliers": 151, "same_leaf_min_inliers": 150}
    with pytest.raises(ValueError, match="must not be above"):
        LinkingSettings.model_validate(values)


@pytest.mark.parametrize(
    ("question", "expected"),
    [("is this rust?", True), ("is this trusty?", False), ("what is it?", False)],
)
def test_mentions_label_matches_whole_words(question, expected):
    assert mentions_label(question, ["rust", "unknown", ""]) is expected


@pytest.mark.parametrize(
    ("content", "box", "flag"),
    [
        ((slice(10, 90), slice(5, 95)), (5, 10, 95, 90), ""),
        ((slice(0, 50), slice(0, 50)), (0, 0, 50, 50), "heavy_padding"),
        ((slice(0, 10), slice(0, 100)), (0, 0, 100, 100), "crop_too_small"),
        ((slice(0, 0), slice(0, 0)), (0, 0, 100, 100), "all_black"),
    ],
)
def test_find_content_box_cuts_black_borders(settings, content, box, flag):
    pixels = np.zeros((100, 100, 3), dtype=np.uint8)
    pixels[content] = 200
    assert find_content_box(pixels, settings.deduplication) == (box, flag)


def test_exact_duplicates_merge_new_questions_and_hold_label_conflicts():
    images = pd.DataFrame(
        {
            "image_id": ["a", "b", "c", "d"],
            "pixel_hash": ["same", "same", "mixed", "mixed"],
            "class_id": ["rust", "rust", "rust", "blight"],
            "n_qa": [2, 2, 1, 1],
        }
    )
    pairs = pd.DataFrame(
        {
            "qa_id": ["a1", "a2", "b1", "b2", "c1", "d1"],
            "image_id": ["a", "a", "b", "b", "c", "d"],
            "question": ["What?", "Why?", "what?", "How?", "What?", "What?"],
        }
    )
    report = {}

    images, pairs, ledger = merge_exact_duplicates(images, pairs, 8, report)

    assert dict(zip(images.image_id, images.quarantine, strict=True)) == {
        "a": "",
        "c": "exact_dup_label_conflict",
        "d": "exact_dup_label_conflict",
    }
    assert dict(zip(pairs.qa_id, pairs.image_id, strict=True)) == {
        "a1": "a",
        "a2": "a",
        "b2": "a",
        "c1": "c",
        "d1": "d",
    }
    assert images.set_index("image_id").n_qa["a"] == 3
    actions = pd.concat(ledger)
    assert set(zip(actions.id, actions.action, strict=True)) == {("b", "drop"), ("b2", "move"), ("b1", "drop")}


def test_groups_chain_above_the_threshold_and_hold_label_conflicts():
    images = build_images(5, class_id=["rust", "rust", "blight", "rust", "rust"])

    grouped, report = group_same_leaf(images, build_matches((0, 1, 100), (1, 2, 120), (3, 4, 99)), 100)

    assert grouped.split_group_id.tolist() == ["G000000", "G000000", "G000000", "G000003", "G000004"]
    assert grouped.quarantine.tolist() == ["", "same_leaf_label_conflict", "same_leaf_label_conflict", "", ""]
    assert report["largest_group"] == 3


def test_groups_refuse_matches_of_other_images():
    with pytest.raises(CurationError, match="does not belong"):
        group_same_leaf(build_images(2), build_matches((0, 1, 200)).assign(a_id="other"), 100)


def test_neighbour_vote_ignores_images_of_the_same_group():
    neighbours = np.array([[1, 2, 3], [0, 2, 3], [3, 0, 1], [2, 0, 1]])
    labels, groups = np.array([0, 0, 1, 1]), np.array(["g", "g", "h", "i"])

    suspected, own_share = vote_by_neighbours(neighbours, labels, groups, 2)

    assert suspected.tolist() == [True, True, False, False]
    assert own_share.tolist() == [0.0, 0.0, 0.5, 0.5]


def test_quality_flags_only_low_sharpness(settings):
    sharpness = np.array([5.0, 5.1, 4.9, 5.0, 0.0, 10.0])
    images = build_images(6, sharpness=sharpness, brightness=100.0, saturation=50.0, width=200, height=200)
    images = images.assign(category="disease", n_qa_orig=5)
    images.loc[0, ["height", "n_qa_orig"]] = [111, 2]

    score_quality(images, np.zeros(6, dtype=int), settings.quality)

    assert images.quality_bad.tolist() == [False, False, False, False, True, False]
    assert images.quality_flags.tolist() == ["", "", "", "", "blurry", ""]
    assert images.low_res.tolist() == [True] + [False] * 5
    assert images.incomplete_qa.tolist() == [True] + [False] * 5


def test_splits_keep_groups_whole_and_are_reproducible():
    groups = np.repeat([f"G{number}" for number in range(100)], 3)
    images = build_images(302, class_id=["rust"] * 300 + ["rare"] * 2, split_group_id=[*groups, "R0", "R1"])

    first, groups = assign_splits(images, min_groups=5, seed=42)
    second, _ = assign_splits(images, min_groups=5, seed=42)

    assert (first.groupby("split_group_id").split.nunique() == 1).all()
    assert groups[groups.class_id == "rust"].split.value_counts().to_dict() == {"train": 70, "test": 20, "val": 10}
    assert set(first[first.class_id == "rare"].split) == {"train"}
    assert first.split.tolist() == second.split.tolist()


def test_selection_applies_the_tiers_in_order():
    images = build_images(4, quarantine=["conflict", "", "", ""])
    images["label_suspect"] = [True, True, False, False]
    images["low_res"] = [True, True, True, False]

    selected = select_images(images, build_matches(), 150)

    assert selected.removed_tier.tolist() == ["T1", "T1", "T2", ""]
    assert selected.removed_reason.tolist() == ["conflict", "label_suspect_consensus", "low_res", ""]


def test_selection_compares_with_kept_images_and_not_with_the_chain():
    # 0-1-2 form a chain. The best image, 1, removes both ends. Without 1, both ends stay.
    images = build_images(3, badness=[0.2, 0.1, 0.3])
    matches = build_matches((0, 1, 150), (1, 2, 150))
    assert select_images(images, matches, 150).removed_tier.tolist() == ["T3", "", "T3"]
    images["badness"] = [0.1, 0.3, 0.2]
    assert select_images(images, matches, 150).removed_tier.tolist() == ["", "T3", ""]


@pytest.mark.parametrize("change", [{"split": ["train", "test"]}, {"class_id": ["corn|rust", "corn|blight"]}])
def test_selection_keeps_matches_across_splits_and_classes(change):
    selected = select_images(build_images(2, **change), build_matches((0, 1, 500)), 150)
    assert selected.removed_tier.tolist() == ["", ""]


def test_each_check_finds_its_planted_error(settings):
    images = build_images(4, split=["train", "train", "val", "test"], n_qa=2)
    images["split_group_id"] = [f"G{row}" for row in range(4)]
    pairs = pd.DataFrame({"image_id": np.repeat(images.image_id, 2).values}).assign(
        qa_id=[f"pair-{row}" for row in range(8)],
        lang="en",
        question="What?",
        answer="Rust",
        question_category=["id", "cause"] * 4,
    )
    pairs["split"] = pairs.image_id.map(images.set_index("image_id").split)
    data = CheckInput(
        settings=settings,
        images=images,
        pairs=pairs,
        ledger=build_ledger("qa", ["dropped"], 1, "removed", "empty_row"),
        source_pair_ids=frozenset([*pairs.qa_id, "dropped"]),
        source_question_mix=pairs.question_category.value_counts(normalize=True),
        removed=pd.DataFrame({"image_id": [], "class_id": [], "split": [], "n_qa": [], "removed_tier": []}),
        strong_matches=build_matches((0, 3, 200)),
    )

    assert all(check(data).passed is not False for check in CHECKS.values())
    planted = find_planted_errors(data)

    assert len(planted) == 7
    assert all(planted.values())
