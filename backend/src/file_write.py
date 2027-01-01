"""Atomic file writes: a temporary sibling file, then a rename over the target."""

from pathlib import Path


def write_text_atomically(path: Path, content: str) -> None:
    """Write `content` to `path` through a sibling .tmp file, then replace.

    The target keeps the default umask mode. A crash leaves the temporary file behind.
    """
    temporary = path.with_suffix(".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)
