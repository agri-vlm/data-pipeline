"""Step 3, part 2: group the same-leaf images and score every image.

- Suspected label error: cleanlab on a DINOv2 linear probe and a neighbour vote on a second encoder.
  An image is suspected only when both agree. Planted label errors measure the recall.
- Quality: sharpness, brightness and saturation against the images of the same visual cluster.
- Typicality: similarity to the center of the class.

Reads `images_s2.parquet` and `same_leaf_pairs.parquet`. Writes `images_s3.parquet` and `report_s3.json`.
"""

import logging
from typing import Any

import numpy as np
import pandas as pd
import torch
from cleanlab.filter import find_label_issues
from sklearn.cluster import MiniBatchKMeans
from sklearn.model_selection import StratifiedGroupKFold

from src.curation.embeddings import embed_encoders, find_neighbours, select_device
from src.curation.groups import group_same_leaf
from src.curation.signals import score_quality, score_typicality, vote_by_neighbours
from src.curation.workspace import Workspace
from src.identifiers import sha256_file

logger = logging.getLogger(__name__)

NEIGHBOUR_POOL = 60


def run(workspace: Workspace) -> dict[str, Any]:
    settings = workspace.settings
    images = pd.read_parquet(workspace.out("images_s2.parquet")).reset_index(drop=True)
    dino, encoder = embed_encoders(workspace, images)
    models = settings.models
    report: dict[str, Any] = {
        "models": {"dino": models.dino, "enc2": models.second_encoder},
        "model_revisions": {
            models.dino: models.dino_revision,
            models.second_encoder: models.second_encoder_revision,
        },
        "emb_sha256": {
            "dino": sha256_file(workspace.out("emb_dino.npy")),
            "enc2": sha256_file(workspace.out("emb_enc2.npy")),
        },
    }
    matches = pd.read_parquet(workspace.out("same_leaf_pairs.parquet"))
    images, grouping = group_same_leaf(images, matches, settings.linking.group_min_inliers)
    report |= grouping
    report |= _score_labels(workspace, images, dino, encoder)

    clusters = max(1, min(settings.quality.visual_clusters, len(images) // 50))
    kmeans = MiniBatchKMeans(n_clusters=clusters, random_state=settings.seed, n_init=3, batch_size=4096)
    report["quality_sensitivity"] = score_quality(images, kmeans.fit_predict(dino), settings.quality)
    for column in ("quality_bad", "low_res", "incomplete_qa"):
        report[column] = int(images[column].sum())
    score_typicality(images, dino)
    report["quarantine"] = images.quarantine.value_counts().to_dict()

    images.to_parquet(workspace.out("images_s3.parquet"), index=False)
    workspace.write_report(report, "report_s3.json")
    logger.info("Score: %d suspected labels, %d bad images", report["consensus_flags"], report["quality_bad"])
    return report


def _score_labels(workspace: Workspace, images: pd.DataFrame, dino: np.ndarray, encoder: np.ndarray) -> dict[str, Any]:
    """Add the label columns to `images`. A class with too few groups is not scored."""
    settings = workspace.settings.label_check
    group_counts = images.groupby("class_id").split_group_id.nunique()
    classes = sorted(group_counts[group_counts >= settings.min_groups].index)
    scored = images.class_id.isin(classes).values
    rows = np.where(scored)[0]
    numbers = {class_id: number for number, class_id in enumerate(classes)}
    labels = np.array([numbers[class_id] for class_id in images.class_id.values[rows]])
    groups = images.split_group_id.values[rows]
    features = dino[rows]
    neighbours, _ = find_neighbours(encoder[rows], NEIGHBOUR_POOL)

    probabilities, by_probe, by_vote, own_share = _suspect(workspace, features, neighbours, labels, groups)
    consensus = by_probe & by_vote
    columns = {
        "self_conf": probabilities[np.arange(len(labels)), labels],
        "cl_issue": by_probe,
        "knn_issue": by_vote,
        "knn_own_share": own_share,
        "label_suspect": consensus,
    }
    for name, values in columns.items():
        column = np.full(len(images), np.nan if values.dtype.kind == "f" else False, dtype=values.dtype)
        column[rows] = values
        images[name] = column
    images["label_status"] = np.where(scored, "scored", "not_scored")
    report: dict[str, Any] = {
        "label_eligible_classes": len(classes),
        "label_not_scored_images": int((~scored).sum()),
        "cl_flags": int(by_probe.sum()),
        "knn_flags": int(by_vote.sum()),
        "consensus_flags": int(consensus.sum()),
        "probe_oof_accuracy": round(float((probabilities.argmax(axis=1) == labels).mean()), 4),
    }
    for count in settings.reported_neighbours:
        report[f"knn_k{count}_flags"] = int(vote_by_neighbours(neighbours, labels, groups, count)[0].sum())

    planted = _plant_errors(workspace, labels, probabilities)
    changed = planted != labels
    _, probe_found, vote_found, _ = _suspect(workspace, features, neighbours, planted, groups)
    found = probe_found & vote_found
    clean = ~changed & ~consensus
    report["noise_test"] = {
        "flipped": int(changed.sum()),
        "recall_consensus": round(float(found[changed].mean()), 4),
        "recall_cleanlab": round(float(probe_found[changed].mean()), 4),
        "recall_knn": round(float(vote_found[changed].mean()), 4),
        "false_flag_rate_consensus": round(float(found[clean].mean()), 5),
    }
    return report


def _suspect(
    workspace: Workspace, features: np.ndarray, neighbours: np.ndarray, labels: np.ndarray, groups: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    probabilities = _predict_out_of_fold(workspace, features, labels, groups)
    by_probe = find_label_issues(labels=labels, pred_probs=probabilities, filter_by="prune_by_noise_rate")
    by_vote, own_share = vote_by_neighbours(neighbours, labels, groups, workspace.settings.label_check.neighbours)
    return probabilities, by_probe, by_vote, own_share


def _plant_errors(workspace: Workspace, labels: np.ndarray, probabilities: np.ndarray) -> np.ndarray:
    """Change a share of the labels to the class that the probe confuses most often."""
    random = np.random.default_rng(workspace.settings.seed)
    confusion = np.zeros((probabilities.shape[1],) * 2)
    np.add.at(confusion, labels, probabilities)
    np.fill_diagonal(confusion, -1)
    count = max(1, int(workspace.settings.label_check.planted_error_share * len(labels)))
    chosen = random.choice(len(labels), count, replace=False)
    planted = labels.copy()
    planted[chosen] = confusion[labels[chosen]].argmax(axis=1)
    return planted


def _predict_out_of_fold(
    workspace: Workspace, features: np.ndarray, labels: np.ndarray, groups: np.ndarray
) -> np.ndarray:
    """Predict each image with a linear probe that did not see the image or its group."""
    settings, seed = workspace.settings.label_check, workspace.settings.seed
    device = select_device()
    class_count = labels.max() + 1
    probabilities = np.zeros((len(labels), class_count), dtype=np.float32)
    folds = StratifiedGroupKFold(n_splits=settings.folds, shuffle=True, random_state=seed)
    for number, (train, held_out) in enumerate(folds.split(features, labels, groups)):
        torch.manual_seed(seed + number)
        mean, deviation = features[train].mean(axis=0), features[train].std(axis=0) + 1e-6
        inputs = torch.from_numpy((features[train] - mean) / deviation).to(device)
        targets = torch.from_numpy(labels[train]).to(device)
        probe = torch.nn.Linear(features.shape[1], class_count).to(device)
        optimizer = torch.optim.AdamW(probe.parameters(), lr=1e-3, weight_decay=1e-4)
        for _ in range(settings.probe_epochs):
            for batch in torch.randperm(len(train), device=device).split(4096):
                loss = torch.nn.functional.cross_entropy(probe(inputs[batch]), targets[batch])
                optimizer.zero_grad()
                loss.backward()
                optimizer.step()
        with torch.no_grad():
            outputs = probe(torch.from_numpy((features[held_out] - mean) / deviation).to(device))
            probabilities[held_out] = torch.softmax(outputs, dim=1).cpu().numpy()
    return probabilities
