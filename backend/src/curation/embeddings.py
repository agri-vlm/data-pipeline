"""Image embeddings and cosine neighbours. Needs the `curation` dependency group."""

import logging
import urllib.request
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pandas as pd
import timm
import torch
from PIL import Image, ImageOps
from torch.utils.data import DataLoader, Dataset
from transformers import AutoModel

from src.curation.settings import ModelSettings
from src.curation.workspace import CurationError, Workspace
from src.identifiers import sha256_file

logger = logging.getLogger(__name__)

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
ENCODER_SHORT_SIDE, ENCODER_CROP = 256, 224


def select_device() -> str:
    if torch.cuda.is_available():
        return "cuda"
    return "mps" if torch.backends.mps.is_available() else "cpu"


def load_image(image_dir: Path, image_id: str, box: Sequence[int]) -> Image.Image:
    """Open an image upright, without its black border."""
    with Image.open(image_dir / image_id) as image:
        return ImageOps.exif_transpose(image).convert("RGB").crop(tuple(int(value) for value in box))


def prepare_center_crop(image: Image.Image, short_side: int, crop: int) -> torch.Tensor:
    """Resize the short side, cut the center square, and normalize with the ImageNet statistics."""
    width, height = image.size
    scale = short_side / min(width, height)
    image = image.resize((max(crop, round(width * scale)), max(crop, round(height * scale))), Image.BICUBIC)
    width, height = image.size
    left, top = (width - crop) // 2, (height - crop) // 2
    pixels = np.asarray(image.crop((left, top, left + crop, top + crop)), dtype=np.float32) / 255
    return torch.from_numpy(((pixels - IMAGENET_MEAN) / IMAGENET_STD).transpose(2, 0, 1))


class _CenterCrops(Dataset):
    def __init__(self, image_dir: Path, images: pd.DataFrame, short_side: int, crop: int) -> None:
        self._image_dir = image_dir
        self._ids, self._boxes = images.image_id.tolist(), images.box.tolist()
        self._short_side, self._crop = short_side, crop

    def __len__(self) -> int:
        return len(self._ids)

    def __getitem__(self, index: int) -> torch.Tensor:
        image = load_image(self._image_dir, self._ids[index], self._boxes[index])
        return prepare_center_crop(image, self._short_side, self._crop)


def load_dino(models: ModelSettings, device: str) -> torch.nn.Module:
    return AutoModel.from_pretrained(models.dino, revision=models.dino_revision).eval().to(device)


def load_sscd(workspace: Workspace, device: str) -> torch.jit.ScriptModule:
    """Load the SSCD copy-detection model and refuse a file with another SHA-256."""
    models = workspace.settings.models
    path = workspace.model_dir / Path(models.sscd_url).name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        urllib.request.urlretrieve(models.sscd_url, partial)
        partial.replace(path)
    if (digest := sha256_file(path)) != models.sscd_sha256:
        raise CurationError(f"{path} has SHA-256 {digest}, but the settings pin {models.sscd_sha256}")
    return torch.jit.load(str(path), map_location=device).eval()


def embed_encoders(workspace: Workspace, images: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Return the DINOv2 and second encoder embeddings, and keep them on disk for the next step."""
    index, first, second = (workspace.out(name) for name in ("emb_index.parquet", "emb_dino.npy", "emb_enc2.npy"))
    if first.exists() and second.exists() and _has_same_images(index, images):
        logger.info("Reusing the saved encoder embeddings")
        return np.load(first).astype(np.float32), np.load(second).astype(np.float32)
    device, models = select_device(), workspace.settings.models
    dino = load_dino(models, device)
    name = f"hf-hub:{models.second_encoder}@{models.second_encoder_revision}"
    encoder = timm.create_model(name, pretrained=True, num_classes=0).eval().to(device)
    dino_parts, encoder_parts = [], []
    with torch.no_grad():
        for batch in _load_batches(workspace, images, ENCODER_SHORT_SIDE, ENCODER_CROP, device):
            with torch.autocast("cuda", dtype=torch.float16, enabled=device == "cuda"):
                dino_output, encoder_output = dino(pixel_values=batch).pooler_output, encoder(batch)
            dino_parts.append(_normalize(dino_output))
            encoder_parts.append(_normalize(encoder_output))
    dino_embeddings, encoder_embeddings = np.concatenate(dino_parts), np.concatenate(encoder_parts)
    np.save(first, dino_embeddings)
    np.save(second, encoder_embeddings)
    images[["image_id"]].to_parquet(index, index=False)
    return dino_embeddings.astype(np.float32), encoder_embeddings.astype(np.float32)


def embed_sscd(workspace: Workspace, images: pd.DataFrame) -> np.ndarray:
    """Return the SSCD embeddings, and keep them on disk for the leakage check."""
    index, path = workspace.out("emb_sscd_index.parquet"), workspace.out("emb_sscd.npy")
    if path.exists() and _has_same_images(index, images):
        logger.info("Reusing the saved SSCD embeddings")
        return np.load(path).astype(np.float32)
    device, size = select_device(), workspace.settings.linking.sscd_size
    model = load_sscd(workspace, device)
    parts = []
    with torch.no_grad():
        for batch in _load_batches(workspace, images, size, size, device):
            with torch.autocast("cuda", dtype=torch.float16, enabled=device == "cuda"):
                output = model(batch)
            parts.append(_normalize(output))
    embeddings = np.concatenate(parts)
    np.save(path, embeddings)
    images[["image_id"]].to_parquet(index, index=False)
    return embeddings.astype(np.float32)


def find_neighbours(embeddings: np.ndarray, count: int, chunk: int = 4096) -> tuple[np.ndarray, np.ndarray]:
    """Return the indices and cosine similarities of the nearest other images. The vectors are normalized."""
    device = select_device()
    count = min(count, len(embeddings) - 1)
    gallery = torch.from_numpy(embeddings).to(device)
    indices = np.empty((len(embeddings), count), dtype=np.int64)
    similarities = np.empty((len(embeddings), count), dtype=np.float32)
    for start in range(0, len(embeddings), chunk):
        scores = gallery[start : start + chunk] @ gallery.T
        rows = torch.arange(len(scores), device=device)
        scores[rows, rows + start] = -2  # An image is not its own neighbour.
        # The extra neighbour keeps the order of ties equal to the published ver 1.
        values, found = torch.topk(scores, count + 1, dim=1)
        indices[start : start + chunk] = found[:, :count].cpu().numpy()
        similarities[start : start + chunk] = values[:, :count].cpu().numpy()
    return indices, similarities


def _load_batches(workspace: Workspace, images: pd.DataFrame, short_side: int, crop: int, device: str):
    loader = DataLoader(
        _CenterCrops(workspace.image_dir, images, short_side, crop),
        batch_size=workspace.settings.runtime.batch_size,
        num_workers=workspace.workers,
        pin_memory=device == "cuda",
    )
    logger.info("Embedding %d images on %s", len(images), device)
    for number, batch in enumerate(loader):
        if number % 100 == 0:
            logger.info("  batch %d of %d", number + 1, len(loader))
        yield batch.to(device, non_blocking=True)


def _normalize(output: torch.Tensor) -> np.ndarray:
    return torch.nn.functional.normalize(output.float(), dim=1).cpu().numpy().astype(np.float16)


def _has_same_images(index: Path, images: pd.DataFrame) -> bool:
    return index.exists() and pd.read_parquet(index).image_id.tolist() == images.image_id.tolist()
