"""Find image files under a root and read their media type from the header."""

from pathlib import Path


def resolve_image_path(images_root: Path, image_reference: str, image_id: str) -> Path | None:
    root = images_root.resolve()
    for relative_name in (image_reference, image_id):
        candidate = (root / relative_name).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return candidate
    return None


def find_image(images_root: Path, image_reference: str, image_id: str) -> tuple[Path, str] | None:
    """Find a readable image file and its media type, or None when unavailable."""
    path = resolve_image_path(images_root, image_reference, image_id)
    if path and (media_type := image_media_type(path)):
        return path, media_type
    return None


def image_media_type(path: Path) -> str | None:
    try:
        with path.open("rb") as image:
            header = image.read(12)
    except OSError:
        return None
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    return None
