"""Step 3, part 1: find image pairs that show the same leaf. Needs a GPU for a full source.

1. Candidates: the nearest DINOv2 and SSCD neighbours of each image.
2. Match: XFeat keypoints of image A in 8 orientations against image B, because XFeat does not tolerate
   rotation. The orientation with the most good mutual matches goes to RANSAC.
3. Score: the number of keypoints that fit one homography.

The scores go to shards, so a stopped run continues from the last shard. `runtime.prior_scores_dir`
reuses the scores of an earlier run for the same pairs of images.
Reads `images_s2.parquet`. Writes `same_leaf_pairs.parquet` and `report_same_leaf.json`.
"""

import hashlib
import json
import logging
from collections import OrderedDict
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pandas as pd
import torch
from PIL import Image

from src.curation.embeddings import embed_encoders, embed_sscd, find_neighbours, load_image
from src.curation.settings import LinkingSettings
from src.curation.workspace import CurationError, Workspace
from src.identifiers import sha256_file

logger = logging.getLogger(__name__)

XFEAT_REPOSITORY = "verlab/accelerated_features"
GOOD_MATCH_COSINE = 0.82
MIN_MATCHES = 8
RANSAC_PIXELS = 3.5
SCORE_COLUMNS = ["orient", "n_good", "n_mutual", "inliers"]

Features = tuple[torch.Tensor, torch.Tensor]
Match = tuple[int, int, np.ndarray | None, np.ndarray | None]


def run(workspace: Workspace) -> dict[str, Any]:
    linking = workspace.settings.linking
    images = pd.read_parquet(workspace.out("images_s2.parquet")).reset_index(drop=True)
    dino, _ = embed_encoders(workspace, images)
    sscd = embed_sscd(workspace, images)
    dino_neighbours, _ = find_neighbours(dino, linking.dino_k)
    sscd_neighbours, _ = find_neighbours(sscd, linking.sscd_k)
    candidates = build_candidates(dino_neighbours, sscd_neighbours)
    report: dict[str, Any] = {
        "models": {"sscd": workspace.settings.models.sscd_url, "xfeat": _name_xfeat(workspace)},
        "params": {
            **linking.model_dump(),
            # An earlier run is reusable only when these two values agree.
            "xfeat_top_k": linking.keypoints,
            "xfeat_side": linking.side,
        },
        "sscd_sha256": workspace.settings.models.sscd_sha256,
        "emb_sscd_sha256": sha256_file(workspace.out("emb_sscd.npy")),
        "candidate_pairs": len(candidates),
        "candidate_pairs_dino_only": int((candidates.from_dino & ~candidates.from_sscd).sum()),
        "candidate_pairs_sscd_only": int((~candidates.from_dino & candidates.from_sscd).sum()),
        "candidate_pairs_both": int((candidates.from_dino & candidates.from_sscd).sum()),
    }

    known, missing = split_by_prior(images, candidates, _load_prior_scores(workspace))
    report["pairs_reused"], report["pairs_scored_new"] = len(known), len(missing)
    logger.info("Link: %d candidate pairs, %d already scored", len(candidates), len(known))
    matcher = Matcher(workspace)
    scored = _score_pairs(workspace, images, missing, matcher)
    matches = pd.concat([known, scored], ignore_index=True).sort_values(["a", "b"]).reset_index(drop=True)
    if len(matches) != len(candidates) or matches.inliers.isna().any():
        raise CurationError("Some candidate pairs have no match score")
    report["calibration"] = _calibrate(workspace, images, candidates, matcher)

    same_leaf = matches.inliers >= linking.group_min_inliers
    matches["same_leaf"] = same_leaf
    matches["a_id"] = images.image_id.values[matches.a]
    matches["b_id"] = images.image_id.values[matches.b]
    matches["same_class"] = images.class_id.values[matches.a] == images.class_id.values[matches.b]
    matches.to_parquet(workspace.out("same_leaf_pairs.parquet"), index=False)
    report["same_leaf_edges"] = int(same_leaf.sum())
    report["same_leaf_edges_cross_class"] = int((same_leaf & ~matches.same_class).sum())
    report["inliers_hist"] = {
        f">={count}": int((matches.inliers >= count).sum()) for count in (40, 60, 100, 200, 500, 1000)
    }
    workspace.write_report(report, "report_same_leaf.json")
    logger.info("Link: %d same-leaf pairs", report["same_leaf_edges"])
    return report


def build_candidates(dino_neighbours: np.ndarray, sscd_neighbours: np.ndarray) -> pd.DataFrame:
    """Return each unordered pair once, with the model or models that found it."""

    def list_edges(neighbours: np.ndarray, column: str) -> pd.DataFrame:
        source = np.repeat(np.arange(len(neighbours)), neighbours.shape[1])
        target = neighbours.ravel()
        edges = pd.DataFrame({"a": np.minimum(source, target), "b": np.maximum(source, target)})
        return edges[edges.a != edges.b].drop_duplicates().assign(**{column: True})

    pairs = list_edges(dino_neighbours, "from_dino").merge(
        list_edges(sscd_neighbours, "from_sscd"), on=["a", "b"], how="outer"
    )
    pairs["from_dino"] = pairs.from_dino.eq(True)
    pairs["from_sscd"] = pairs.from_sscd.eq(True)
    return pairs.sort_values(["a", "b"]).reset_index(drop=True)


def split_by_prior(
    images: pd.DataFrame, pairs: pd.DataFrame, prior: pd.DataFrame | None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Separate the pairs with an earlier score from the pairs to score now. The key is the two image IDs."""
    if prior is None:
        return pairs.iloc[:0].assign(**dict.fromkeys(SCORE_COLUMNS, 0)), pairs
    ids = images.image_id.values
    first, second = ids[pairs.a], ids[pairs.b]
    keyed = pairs.assign(low_id=np.minimum(first, second), high_id=np.maximum(first, second))
    joined = keyed.merge(prior, on=["low_id", "high_id"], how="left").drop(columns=["low_id", "high_id"])
    known = joined.inliers.notna()
    return (
        joined[known].astype(dict.fromkeys(SCORE_COLUMNS, "int64")),
        joined[~known].drop(columns=SCORE_COLUMNS).reset_index(drop=True),
    )


def rotate_and_flip(pixels: np.ndarray) -> list[np.ndarray]:
    """Return 8 orientations: 4 rotations, without and with a horizontal flip."""
    return [
        np.ascontiguousarray(np.rot90(pixels[:, ::-1] if flipped else pixels, turns))
        for flipped in (False, True)
        for turns in range(4)
    ]


def count_inliers(first: np.ndarray | None, second: np.ndarray | None) -> int:
    """Count the matches that fit one homography."""
    if first is None or second is None or len(first) < MIN_MATCHES:
        return 0
    _, mask = cv2.findHomography(first, second, cv2.USAC_MAGSAC, RANSAC_PIXELS, maxIters=1000, confidence=0.999)
    return int(mask.sum()) if mask is not None else 0


def load_xfeat(revision: str, keypoints: int) -> Any:
    """Load the code and the weights from one commit. The hub file of the repository follows its main branch."""
    model = torch.hub.load(
        f"{XFEAT_REPOSITORY}:{revision}", "XFeat", pretrained=False, top_k=keypoints, trust_repo=True
    )
    weights = torch.hub.load_state_dict_from_url(
        f"https://github.com/{XFEAT_REPOSITORY}/raw/{revision}/weights/xfeat.pt",
        map_location=model.dev,
        file_name=f"xfeat_{revision[:12]}.pt",
    )
    model.net.load_state_dict(weights)
    return model.eval()


class Matcher:
    """Extract XFeat keypoints and match image pairs on one device."""

    def __init__(self, workspace: Workspace) -> None:
        settings = workspace.settings
        self._linking: LinkingSettings = settings.linking
        self._image_dir = workspace.image_dir
        self._batch_size = settings.runtime.match_batch_size
        self._model = load_xfeat(settings.models.xfeat_revision, settings.linking.keypoints)

    def load_square(self, image_id: str, box: Sequence[int]) -> np.ndarray:
        return self.resize_square(load_image(self._image_dir, image_id, box))

    def resize_square(self, image: Image.Image) -> np.ndarray:
        """Stretch to a square, so that all orientations have one size. A homography still describes the pair."""
        side = self._linking.side
        return np.asarray(image.resize((side, side), Image.BICUBIC), dtype=np.uint8)

    @torch.inference_mode()
    def extract(self, arrays: list[np.ndarray]) -> list[Features]:
        features: list[Features] = []
        for start in range(0, len(arrays), self._batch_size):
            batch = torch.from_numpy(np.stack(arrays[start : start + self._batch_size]))
            batch = batch.to(self._model.dev).permute(0, 3, 1, 2).float() / 255
            for output in self._model.detectAndCompute(batch, top_k=self._linking.keypoints):
                features.append((output["keypoints"].float(), output["descriptors"].half()))
        return features

    @torch.inference_mode()
    def match(self, orientations: list[Features], other: Features) -> Match:
        """Return the best orientation, its number of good matches, and the matched points of both images."""
        other_points, other_descriptors = other
        best_orientation, best_good = -1, -1
        best_points: tuple[torch.Tensor, torch.Tensor] | None = None
        if len(other_descriptors) >= MIN_MATCHES:
            for orientation, (points, descriptors) in enumerate(orientations):
                if len(descriptors) < MIN_MATCHES:
                    continue
                similarity = descriptors @ other_descriptors.T
                values, forward = similarity.max(1)
                backward = similarity.argmax(0)
                mutual = backward[forward] == torch.arange(len(forward), device=similarity.device)
                good = int((mutual & (values > GOOD_MATCH_COSINE)).sum())
                if good > best_good:
                    rows = torch.nonzero(mutual).squeeze(1)
                    best_orientation, best_good = orientation, good
                    best_points = points[rows], other_points[forward[rows]]
        if best_points is None:
            return -1, -1, None, None
        return best_orientation, best_good, best_points[0].cpu().numpy(), best_points[1].cpu().numpy()


class _FeatureCache:
    """Keep the features of the most recent images on the device."""

    def __init__(self, matcher: Matcher, images: pd.DataFrame, pool: ThreadPoolExecutor, size: int) -> None:
        self._matcher, self._pool, self._size = matcher, pool, size
        self._ids, self._boxes = images.image_id.values, images.box.values
        self._features: OrderedDict[int, Features] = OrderedDict()

    def load_arrays(self, rows: Sequence[int]) -> list[np.ndarray]:
        return list(self._pool.map(lambda row: self._matcher.load_square(self._ids[row], self._boxes[row]), rows))

    def put(self, row: int, features: Features) -> None:
        self._features[row] = features

    def get(self, rows: Sequence[int]) -> list[Features]:
        missing = [row for row in dict.fromkeys(rows) if row not in self._features]
        if missing:
            for row, features in zip(missing, self._matcher.extract(self.load_arrays(missing)), strict=True):
                self._features[row] = features
        found = [self._features[row] for row in rows]
        for row in rows:
            self._features.move_to_end(row)
        while len(self._features) > self._size:
            self._features.popitem(last=False)
        return found


def _score_pairs(workspace: Workspace, images: pd.DataFrame, pairs: pd.DataFrame, matcher: Matcher) -> pd.DataFrame:
    """Score the pairs shard by shard. A saved shard is not scored again."""
    if pairs.empty:
        return pairs.assign(**dict.fromkeys(SCORE_COLUMNS, 0))
    settings = workspace.settings
    directory = workspace.checkpoint_dir / _hash_inputs(workspace, images, pairs)
    directory.mkdir(parents=True, exist_ok=True)
    partners = pairs.groupby("a").b.apply(np.array)
    classes = images.class_id.values
    # Image B is usually of the same class, so this order keeps it in the cache.
    queries = sorted(partners.index, key=lambda row: (classes[row], row))
    size = settings.linking.images_per_shard
    shards = [queries[start : start + size] for start in range(0, len(queries), size)]
    paths = [directory / f"shard_{number:04d}.parquet" for number in range(len(shards))]
    with (
        ThreadPoolExecutor(max(4, 2 * workspace.workers)) as readers,
        ThreadPoolExecutor(max(2, workspace.workers)) as solvers,
    ):
        cache = _FeatureCache(matcher, images, readers, settings.runtime.cached_images)
        for number, (shard, path) in enumerate(zip(shards, paths, strict=True), start=1):
            if path.exists():
                continue
            scores = _score_shard(shard, partners, matcher, cache, solvers, settings.runtime.query_batch_size)
            partial = path.with_suffix(".part")
            scores.to_parquet(partial, index=False)
            partial.replace(path)
            logger.info("  shard %d of %d", number, len(shards))
    return pairs.merge(pd.concat(pd.read_parquet(path) for path in paths), on=["a", "b"], how="left")


def _score_shard(
    shard: list[int],
    partners: pd.Series,
    matcher: Matcher,
    cache: _FeatureCache,
    solvers: ThreadPoolExecutor,
    query_batch_size: int,
) -> pd.DataFrame:
    rows = []
    for start in range(0, len(shard), query_batch_size):
        queries = shard[start : start + query_batch_size]
        arrays = cache.load_arrays(queries)
        features = matcher.extract([turned for pixels in arrays for turned in rotate_and_flip(pixels)])
        for position, a in enumerate(queries):
            orientations = features[8 * position : 8 * position + 8]
            cache.put(a, orientations[0])
            for b, other in zip(partners[a], cache.get(list(partners[a])), strict=True):
                orientation, good, first, second = matcher.match(orientations, other)
                mutual = len(first) if first is not None else 0
                rows.append((a, b, orientation, good, mutual, solvers.submit(count_inliers, first, second)))
    return pd.DataFrame([(*row[:-1], row[-1].result()) for row in rows], columns=["a", "b", *SCORE_COLUMNS])


def _hash_inputs(workspace: Workspace, images: pd.DataFrame, pairs: pd.DataFrame) -> str:
    """Name the shard folder by its inputs, so that other candidates or settings never reuse a shard."""
    linking = workspace.settings.linking
    values = (workspace.settings.models.xfeat_revision, linking.keypoints, linking.side, linking.images_per_shard)
    digest = hashlib.sha256(pairs[["a", "b"]].to_numpy().tobytes())
    digest.update(images.image_id.str.cat().encode())
    digest.update(repr(values).encode())
    return digest.hexdigest()[:12]


def _load_prior_scores(workspace: Workspace) -> pd.DataFrame | None:
    """Read the scores of an earlier run. Refuse scores from another model version or image size."""
    directory: Path | None = workspace.settings.runtime.prior_scores_dir
    if directory is None:
        return None
    linking = workspace.settings.linking
    report = json.loads((directory / "report_same_leaf.json").read_text(encoding="utf-8"))
    found = (report["models"]["xfeat"], report["params"]["xfeat_top_k"], report["params"]["xfeat_side"])
    expected = (_name_xfeat(workspace), linking.keypoints, linking.side)
    if found != expected:
        raise CurationError(f"The earlier match scores used {found}, but the settings are {expected}")
    scores = pd.read_parquet(directory / "same_leaf_pairs.parquet", columns=["a_id", "b_id", *SCORE_COLUMNS])
    return (
        scores.assign(low_id=np.minimum(scores.a_id, scores.b_id), high_id=np.maximum(scores.a_id, scores.b_id))
        .drop(columns=["a_id", "b_id"])
        .drop_duplicates(["low_id", "high_id"])
    )


def _name_xfeat(workspace: Workspace) -> str:
    return f"{XFEAT_REPOSITORY}@{workspace.settings.models.xfeat_revision}"


def _calibrate(
    workspace: Workspace, images: pd.DataFrame, candidates: pd.DataFrame, matcher: Matcher
) -> dict[str, Any]:
    """Score images against an altered copy of themselves, and against another image of their class."""
    settings = workspace.settings
    random = np.random.default_rng(settings.seed)
    count = min(settings.linking.calibration_images, len(images))
    known = set(zip(candidates.a, candidates.b, strict=True))
    rows_by_class = images.groupby("class_id").indices
    copies, others = [], []
    for row in images.sample(count, random_state=settings.seed).index:
        pixels = matcher.load_square(images.image_id[row], images.box[row])
        orientations = matcher.extract(rotate_and_flip(pixels))
        altered = matcher.resize_square(Image.fromarray(_alter(pixels, random)))
        copies.append(count_inliers(*matcher.match(orientations, matcher.extract([altered])[0])[2:]))
        nearby = random.permutation(rows_by_class[images.class_id[row]])[:5]
        unrelated = [other for other in nearby if other != row and (min(row, other), max(row, other)) not in known]
        if unrelated:
            other = matcher.load_square(images.image_id[unrelated[0]], images.box[unrelated[0]])
            others.append(count_inliers(*matcher.match(orientations, matcher.extract([other])[0])[2:]))
    threshold = settings.linking.same_leaf_min_inliers
    result = {
        "n_pos": len(copies),
        "n_neg": len(others),
        "pos": _list_percentiles(copies),
        "neg": _list_percentiles(others),
        "pos_recall_at_T": round(float(np.mean(np.array(copies) >= threshold)), 4),
        "neg_rate_at_T": round(float(np.mean(np.array(others) >= threshold)), 4) if others else None,
    }
    if result["pos_recall_at_T"] < 0.95 or (others and np.percentile(others, 99.5) >= threshold):
        logger.warning("The match calibration does not support %d inliers: %s", threshold, result)
    return result


def _alter(pixels: np.ndarray, random: np.random.Generator) -> np.ndarray:
    """Rotate, maybe flip, and cut 65-85% of each side."""
    pixels = np.rot90(pixels, int(random.integers(1, 4)))
    if random.random() < 0.5:
        pixels = pixels[:, ::-1]
    height, width = pixels.shape[:2]
    share = random.uniform(0.65, 0.85)
    top = int(random.integers(0, int(height * (1 - share)) + 1))
    left = int(random.integers(0, int(width * (1 - share)) + 1))
    return np.ascontiguousarray(pixels[top : top + int(height * share), left : left + int(width * share)])


def _list_percentiles(values: list[int]) -> dict[str, float]:
    return {str(rank): float(np.percentile(values, rank)) for rank in (1, 5, 50, 95, 99, 99.5)} if values else {}
