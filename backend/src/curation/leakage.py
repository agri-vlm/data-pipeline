"""Measure same-leaf leakage from test to train on a random sample of test images.

The check differs from the linking step on purpose, so that it can find the misses of that step:

- It takes more candidates from each model.
- It keeps the aspect ratio, runs RANSAC on all 8 orientations and takes the highest score.
- It embeds the sampled images again and compares them with the saved embeddings.

It also plants altered copies of sampled test images in train. It must find at least 90% of them.
Needs a GPU for a practical run time.
"""

import logging
from typing import Any

import cv2
import numpy as np
import pandas as pd
import torch
from PIL import Image

from src.curation.embeddings import (
    ENCODER_CROP,
    ENCODER_SHORT_SIDE,
    load_dino,
    load_image,
    load_sscd,
    prepare_center_crop,
)
from src.curation.link import count_inliers, load_xfeat, rotate_and_flip
from src.curation.settings import CurationSettings
from src.curation.workspace import Workspace
from src.statistics import Rate

logger = logging.getLogger(__name__)

SEED = 0
PLANTED_COPIES = 20
PLANTED_RECALL_FLOOR = 0.9
ALIGNMENT_SAMPLE = 50
ALIGNMENT_FLOOR = 0.99
CACHED_IMAGES = 4000


class _Scorer:
    def __init__(self, workspace: Workspace, settings: CurationSettings) -> None:
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self._linking = settings.linking
        self._dino = load_dino(settings.models, self.device)
        self._sscd = load_sscd(workspace, self.device)
        self._xfeat = load_xfeat(settings.models.xfeat_revision, settings.linking.keypoints)

    @torch.no_grad()
    def embed(self, images: list[Image.Image]) -> tuple[torch.Tensor, torch.Tensor]:
        size = self._linking.sscd_size
        encoder_input = torch.stack([prepare_center_crop(image, ENCODER_SHORT_SIDE, ENCODER_CROP) for image in images])
        sscd_input = torch.stack([prepare_center_crop(image, size, size) for image in images])
        with torch.autocast("cuda", dtype=torch.float16, enabled=self.device == "cuda"):
            dino = self._dino(pixel_values=encoder_input.to(self.device)).pooler_output
            sscd = self._sscd(sscd_input.to(self.device))
        return self.normalize(dino), self.normalize(sscd)

    def normalize(self, vectors: torch.Tensor | np.ndarray) -> torch.Tensor:
        tensor = torch.as_tensor(vectors, device=self.device).float()
        return torch.nn.functional.normalize(tensor, dim=1)

    def resize(self, image: Image.Image) -> np.ndarray:
        """Resize the long side and keep the aspect ratio."""
        pixels = np.asarray(image)
        height, width = pixels.shape[:2]
        scale = self._linking.side / max(height, width)
        method = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
        return cv2.resize(pixels, (max(8, int(width * scale)), max(8, int(height * scale))), interpolation=method)

    @torch.inference_mode()
    def extract(self, pixels: np.ndarray) -> dict[str, torch.Tensor]:
        batch = torch.from_numpy(pixels).to(self.device).permute(2, 0, 1)[None].float() / 255
        return self._xfeat.detectAndCompute(batch, top_k=self._linking.keypoints)[0]

    def score(self, orientations: list[dict[str, torch.Tensor]], other: dict[str, torch.Tensor]) -> int:
        return max(self._count(features, other) for features in orientations)

    def _count(self, first: dict[str, torch.Tensor], second: dict[str, torch.Tensor]) -> int:
        if min(len(first["descriptors"]), len(second["descriptors"])) < 8:
            return 0
        rows, other_rows = self._xfeat.match(first["descriptors"], second["descriptors"], min_cossim=-1)
        return count_inliers(first["keypoints"][rows].cpu().numpy(), second["keypoints"][other_rows].cpu().numpy())


def check_leakage(workspace: Workspace, settings: CurationSettings) -> dict[str, Any]:
    """Return the measured leakage rate, its 95% interval and the result of the planted copies."""
    checks, threshold = settings.checks, settings.linking.same_leaf_min_inliers
    images = pd.read_parquet(workspace.release_dir / "final" / "images.parquet")
    train = images[images.split == "train"].reset_index(drop=True)
    test = images[images.split == "test"]
    sample = test.sample(min(checks.leakage_sample, len(test)), random_state=SEED)
    scorer = _Scorer(workspace, settings)
    saved = [
        (np.load(workspace.out(f"{name}.npy"), mmap_mode="r"), _index_rows(workspace, index))
        for name, index in (("emb_dino", "emb_index"), ("emb_sscd", "emb_sscd_index"))
    ]
    galleries = [scorer.normalize(vectors[[rows[key] for key in train.image_id]]) for vectors, rows in saved]
    copies = _plant_copies(workspace, sample)
    copy_rows = {image_id: row for row, image_id in enumerate(copies)}
    copy_vectors = scorer.embed(list(copies.values()))

    alignment: list[float] = []
    results = []
    cache: dict[str, dict[str, torch.Tensor]] = {}
    for number, query in enumerate(sample.itertuples(index=False)):
        image = load_image(workspace.image_dir, query.image_id, query.box)
        vectors = [vector[0] for vector in scorer.embed([image])]
        if number < ALIGNMENT_SAMPLE:
            stored = [scorer.normalize(values[[rows[query.image_id]]])[0] for values, rows in saved]
            alignment.append(min(float(new @ old) for new, old in zip(vectors, stored, strict=True)))
        similarities = [gallery @ vector for gallery, vector in zip(galleries, vectors, strict=True)]
        count = min(checks.leakage_k, len(train))
        candidates = {row for scores in similarities for row in torch.topk(scores, count).indices.tolist()}
        orientations = [scorer.extract(turned) for turned in rotate_and_flip(scorer.resize(image))]
        best, best_id = 0, None
        for row in candidates:
            train_id = train.image_id[row]
            if train_id not in cache:
                cache[train_id] = scorer.extract(
                    scorer.resize(load_image(workspace.image_dir, train_id, train.box[row]))
                )
                if len(cache) > CACHED_IMAGES:
                    cache.pop(next(iter(cache)))
            score = scorer.score(orientations, cache[train_id])
            if score > best:
                best, best_id = score, train_id
        planted = None
        if query.image_id in copies:
            # A copy counts only when it would be a candidate among all train images.
            row = copy_rows[query.image_id]
            ranks = [
                int((scores > copy[row] @ vector).sum())
                for scores, copy, vector in zip(similarities, copy_vectors, vectors, strict=True)
            ]
            planted = min(ranks) < checks.leakage_k and (
                scorer.score(orientations, scorer.extract(scorer.resize(copies[query.image_id]))) >= threshold
            )
        results.append(
            {
                "test_id": query.image_id,
                "class_id": query.class_id,
                "best_inliers": best,
                "best_train_id": best_id,
                "injected_hit": planted,
            }
        )
    table = pd.DataFrame(results)
    table.to_csv(workspace.release_dir / "leak_gate.csv", index=False)
    return _summarize(table, alignment, threshold, checks.leakage_ceiling)


def _summarize(table: pd.DataFrame, alignment: list[float], threshold: int, ceiling: float) -> dict[str, Any]:
    leaked = table[table.best_inliers >= threshold]
    rate = Rate(len(leaked), len(table))
    # Two one-sided bounds of 97.5% make one interval of 95%.
    bounds = [rate.calculate_bound(side, 0.975) for side in ("lower", "upper")]
    planted = table.injected_hit.dropna().astype(bool)
    aligned = bool(alignment) and min(alignment) > ALIGNMENT_FLOOR
    return {
        "pass": bool(rate.value is not None and rate.value <= ceiling and aligned),
        "detail": (
            f"{rate.numerator} of {rate.denominator} sampled test images ({rate.value or 0:.2%}) match a train image "
            f"at {threshold} inliers or more, the ceiling is {ceiling:.0%}; saved embeddings match: {aligned}"
        ),
        "rate": rate.value,
        "interval_95": bounds,
        "n_query": rate.denominator,
        "n_leak": rate.numerator,
        "top_classes": leaked.class_id.value_counts().head(10).to_dict(),
        "self_test": {
            "pass": bool(len(planted) and planted.mean() >= PLANTED_RECALL_FLOOR),
            "hits": int(planted.sum()),
            "n": len(planted),
        },
    }


def _plant_copies(workspace: Workspace, sample: pd.DataFrame) -> dict[str, Image.Image]:
    """Rotate and cut some sampled test images, as if they were train images."""
    random = np.random.default_rng(SEED)
    copies = {}
    for query in sample.sample(min(PLANTED_COPIES, len(sample)), random_state=SEED + 1).itertuples(index=False):
        image = load_image(workspace.image_dir, query.image_id, query.box)
        image = image.rotate(90 * int(random.integers(1, 4)), expand=True)
        width, height = image.size
        share = random.uniform(0.65, 0.85)
        left = int(random.integers(0, int(width * (1 - share)) + 1))
        top = int(random.integers(0, int(height * (1 - share)) + 1))
        copies[query.image_id] = image.crop((left, top, left + int(width * share), top + int(height * share)))
    return copies


def _index_rows(workspace: Workspace, name: str) -> dict[str, int]:
    image_ids = pd.read_parquet(workspace.out(f"{name}.parquet")).image_id
    return {image_id: row for row, image_id in enumerate(image_ids)}
