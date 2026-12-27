"""Two small guarantees about files."""
from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path


def write_text(path: Path, text: str) -> None:
    """Replace a file completely or not at all.

    A rename is atomic, so a crash halfway leaves the old file, never half of
    the new one. The process id keeps two processes from sharing a temp file.
    """
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temp.write_text(text)
    temp.replace(path)


@contextmanager
def only_one(path: Path):
    """Hold a lock file for the whole block, or raise BlockingIOError if another
    process has it. The kernel lets go when a process dies, however it dies, so
    a crash cannot leave the lock stuck."""
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
