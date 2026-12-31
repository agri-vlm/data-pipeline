"""Generate RFC 9562 time-sortable identifiers."""

import secrets
import time
from uuid import UUID


def generate_uuid7() -> UUID:
    """Return an RFC 9562 UUIDv7 whose text sorts by creation time in milliseconds."""
    value = (time.time_ns() // 1_000_000) << 80 | secrets.randbits(80)
    value = (value & ~(0xF << 76)) | (0x7 << 76)
    value = (value & ~(0x3 << 62)) | (0x2 << 62)
    return UUID(int=value)
