"""Generate RFC 9562 time-sortable identifiers, and hash files."""

import hashlib
import re
import secrets
import time
from pathlib import Path
from uuid import UUID

SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def generate_uuid7() -> UUID:
    """Return an RFC 9562 UUIDv7 whose text sorts by creation time in milliseconds."""
    value = (time.time_ns() // 1_000_000) << 80 | secrets.randbits(80)
    value = (value & ~(0xF << 76)) | (0x7 << 76)
    value = (value & ~(0x3 << 62)) | (0x2 << 62)
    return UUID(int=value)


def sha256_file(path: Path) -> str:
    """Return the lowercase hexadecimal SHA-256 digest of the file at `path`."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
