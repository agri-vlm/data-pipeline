import pytest

from src.calibration.sample_division import divide_sample

# 30 leaf groups of one, two or three pairs: 60 pairs.
GROUP_BY_PAIR = {f"pair-{group}-{pair}": f"group-{group}" for group in range(30) for pair in range(group % 3 + 1)}


def divide(group_by_pair=GROUP_BY_PAIR, **overrides):
    settings = {"held_out_share": 0.2, "fold_count": 4, "seed": 11} | overrides
    return divide_sample(group_by_pair, **settings)


def collect_groups(pair_ids):
    return {GROUP_BY_PAIR[pair_id] for pair_id in pair_ids}


def test_every_pair_is_in_one_part_and_no_group_is_in_two_parts():
    division = divide()
    parts = [division.held_out, *division.folds]

    assert sorted(pair_id for part in parts for pair_id in part) == sorted(GROUP_BY_PAIR)
    assert sum(len(collect_groups(part)) for part in parts) == 30


def test_held_out_takes_whole_groups_up_to_its_share_and_folds_are_balanced():
    division = divide()
    sizes = [len(fold) for fold in division.folds]

    # 20% of 60 pairs is 12, and the last group can add at most two more.
    assert 12 <= len(division.held_out) <= 14
    assert len(division.folds) == 4
    assert max(sizes) - min(sizes) <= 1


def test_the_result_depends_on_content_and_seed_only():
    reordered = dict(reversed(GROUP_BY_PAIR.items()))

    assert divide(reordered) == divide()
    assert divide(seed=12) != divide()


def test_excluded_groups_never_go_to_held_out_but_stay_in_the_folds():
    excluded = collect_groups(divide().held_out)

    division = divide(excluded_groups=excluded)

    assert not collect_groups(division.held_out) & excluded
    assert excluded <= collect_groups(pair_id for fold in division.folds for pair_id in fold)


@pytest.mark.parametrize(
    "overrides",
    [
        {"excluded_groups": {f"group-{group}" for group in range(28)}},  # held-out cannot fill
        {"fold_count": 30},  # fewer groups left than folds
        {"held_out_share": 0.0},
        {"held_out_share": 1.0},
        {"fold_count": 0},
    ],
)
def test_groups_that_cannot_fill_every_part_are_rejected(overrides):
    with pytest.raises(ValueError):
        divide(**overrides)


def test_a_sample_without_pairs_is_rejected():
    with pytest.raises(ValueError):
        divide({})
