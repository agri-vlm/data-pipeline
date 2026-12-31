"""Advisory file locks that coordinate writers across processes."""

import fcntl
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO


@contextmanager
def hold_lock(path: Path, *, exclusive: bool = False) -> Iterator[TextIO]:
    """Hold an advisory lock on `path` for the duration of the block.

    A shared lock waits until it is available. An exclusive lock fails fast
    with `BlockingIOError` when another process holds the lock.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.open("a")
    try:
        operation = fcntl.LOCK_EX | fcntl.LOCK_NB if exclusive else fcntl.LOCK_SH
        fcntl.flock(lock, operation)
        yield lock
    finally:
        lock.close()
