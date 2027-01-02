"""Label, quality and typicality signals that need no image model."""

import numpy as np
import pandas as pd

from src.curation.settings import QualitySettings

QUALITY_FLAGS = np.array(["blurry", "exposure", "saturation"])


def vote_by_neighbours(
    neighbours: np.ndarray, labels: np.ndarray, groups: np.ndarray, count: int
) -> tuple[np.ndarray, np.ndarray]:
    """Suspect a label when another label has more votes among the nearest images of other groups.

    Returns:
        The suspected images, and the share of votes for the own label.
    """
    suspected = np.zeros(len(labels), dtype=bool)
    own_share = np.zeros(len(labels), dtype=np.float32)
    for row, label in enumerate(labels):
        voters = [other for other in neighbours[row] if groups[other] != groups[row]][:count]
        if not voters:
            continue
        votes = np.bincount(labels[voters], minlength=labels.max() + 1)
        own_share[row] = votes[label] / len(voters)
        suspected[row] = votes[label] < votes.max()
    return suspected, own_share


def score_quality(images: pd.DataFrame, clusters: np.ndarray, settings: QualitySettings) -> dict[str, int]:
    """Add the quality columns to `images`, compared with the other images of the visual cluster."""
    sharpness = _robust_z(images.sharpness.values, clusters)
    brightness = _robust_z(images.brightness.values, clusters)
    saturation = _robust_z(images.saturation.values, clusters)
    images["vis_cluster"] = clusters
    images["z_sharp"], images["z_bright"], images["z_sat"] = sharpness, brightness, saturation
    # Only a low sharpness is bad. Brightness and saturation are bad on both sides.
    deviations = np.stack([np.maximum(-sharpness, 0), np.abs(brightness), np.abs(saturation)], axis=1)
    images["badness"] = deviations.max(axis=1)
    images["quality_flags"] = [",".join(QUALITY_FLAGS[row >= settings.flag_mad]) for row in deviations]
    flag_counts = (deviations >= settings.flag_mad).sum(axis=1)
    images["quality_bad"] = (flag_counts >= 2) | (images.badness.values > settings.hard_mad)
    images["low_res"] = np.minimum(images.width, images.height) < settings.min_side
    images["incomplete_qa"] = (images.category == "disease") & (images.n_qa_orig <= settings.incomplete_max_pairs)
    return {
        str(limit): int((((deviations >= limit).sum(axis=1) >= 2) | (deviations.max(axis=1) > limit + 0.5)).sum())
        for limit in settings.reported_mads
    }


def score_typicality(images: pd.DataFrame, embeddings: np.ndarray) -> None:
    """Add the cosine similarity of each image to the center of its class, and its rank in the class."""
    typicality = np.zeros(len(images), dtype=np.float32)
    for rows in images.groupby("class_id").indices.values():
        center = embeddings[rows].mean(axis=0)
        center /= np.linalg.norm(center) + 1e-9
        typicality[rows] = embeddings[rows] @ center
    images["typicality"] = typicality
    images["typicality_pct"] = images.groupby("class_id").typicality.rank(pct=True, method="first")


def _robust_z(values: np.ndarray, clusters: np.ndarray) -> np.ndarray:
    """Return the distance to the cluster median in scaled median absolute deviations."""
    scores = np.zeros(len(values), dtype=np.float32)
    overall = 1.4826 * np.nanmedian(np.abs(values - np.nanmedian(values))) + 1e-6
    for cluster in np.unique(clusters):
        members = clusters == cluster
        median = np.nanmedian(values[members])
        deviation = 1.4826 * np.nanmedian(np.abs(values[members] - median))
        scores[members] = (values[members] - median) / (deviation if deviation > 1e-6 else overall)
    return np.nan_to_num(scores)
