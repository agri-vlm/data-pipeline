"""Divide the calibration sample into a held-out set and tuning folds by leaf group."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from random import Random


@dataclass(frozen=True)
class SampleDivision:
    """The pair IDs of the held-out set and of each tuning fold."""

    held_out: tuple[str, ...]
    folds: tuple[tuple[str, ...], ...]


def divide_sample(
    group_by_pair: Mapping[str, str],
    *,
    held_out_share: float,
    fold_count: int,
    seed: int,
    excluded_groups: Collection[str] = (),
) -> SampleDivision:
    """Take the held-out set first, then make balanced folds, always with whole leaf groups.

    Held-out takes shuffled groups until it holds its share of all pairs, so the last group can take it
    over that share. The folds follow GroupKFold: the largest group goes to the smallest fold.

    Args:
        group_by_pair: The leaf group of each pair ID.
        held_out_share: Share of the pairs for the held-out set, between 0 and 1.
        fold_count: Number of tuning folds.
        seed: Seed of the shuffle.
        excluded_groups: Groups that must not go to held-out, such as those of an opened held-out set.

    Returns:
        The division, with sorted pair IDs in each part.

    Raises:
        ValueError: A setting is out of range, or the groups cannot fill held-out and every fold.
    """
    if not 0 < held_out_share < 1 or fold_count < 1:
        raise ValueError("The held-out share must be between 0 and 1, and there must be at least one fold")
    pairs_by_group: dict[str, list[str]] = {}
    for pair_id, group_id in sorted(group_by_pair.items()):
        pairs_by_group.setdefault(group_id, []).append(pair_id)
    group_ids = sorted(pairs_by_group)
    Random(seed).shuffle(group_ids)

    target = max(1, round(held_out_share * len(group_by_pair)))
    held_out: list[str] = []
    remaining: list[str] = []
    for group_id in group_ids:
        if len(held_out) < target and group_id not in excluded_groups:
            held_out += pairs_by_group[group_id]
        else:
            remaining.append(group_id)
    if len(held_out) < target or len(remaining) < fold_count:
        raise ValueError(f"{len(group_ids)} leaf groups cannot fill held-out and {fold_count} folds")

    folds: list[list[str]] = [[] for _ in range(fold_count)]
    for group_id in sorted(remaining, key=lambda group_id: len(pairs_by_group[group_id]), reverse=True):
        min(folds, key=len).extend(pairs_by_group[group_id])
    return SampleDivision(tuple(sorted(held_out)), tuple(tuple(sorted(fold)) for fold in folds))
