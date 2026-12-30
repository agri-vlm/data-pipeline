"""Validate ZIP members before reading source images."""

import stat
from collections.abc import Iterator
from pathlib import Path, PurePosixPath, PureWindowsPath
from zipfile import ZipFile, ZipInfo

IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})


def iter_zip_entries(archive: ZipFile, path: Path) -> Iterator[tuple[str, ZipInfo]]:
    """Yield images after checking each ZIP member, including unused sidecar files."""
    for entry in archive.infolist():
        entry_path = PurePosixPath(entry.filename.replace("\\", "/"))
        if PureWindowsPath(entry.filename).anchor or ".." in entry_path.parts:
            raise ValueError(f"unsafe zip entry {entry.filename!r} in {path.name}")
        if stat.S_ISLNK(entry.external_attr >> 16):
            raise ValueError(f"unsafe symlink entry {entry.filename!r} in {path.name}")
        if entry.flag_bits & 1:
            raise ValueError(f"encrypted zip entry in {path.name}")
        name = entry_path.name
        if not entry.is_dir() and not name.startswith(".") and entry_path.suffix.lower() in IMAGE_SUFFIXES:
            yield name, entry
