"""An exclusive lock that serializes file updates across processes.

``threading.Lock`` only serializes within one process. Files that both the
CLI and the API server rewrite (the memory fact store, the MCP servers file)
need the read -> modify -> write cycle serialized between processes too, or
one writer silently drops the other's change.
"""

from __future__ import annotations

import errno
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

if sys.platform != "win32":
    import fcntl

_WINDOWS_LOCK_RETRY_SECONDS = 0.01
_WINDOWS_LOCK_RETRY_ERRNOS = {errno.EACCES, errno.EAGAIN, errno.EDEADLK}
_WINDOWS_LOCK_RETRY_WINERRORS = {33}  # ERROR_LOCK_VIOLATION


def lock_windows_blocking(
    file_obj: Any,
    *,
    locking_api: Any | None = None,
    retry_interval: float = _WINDOWS_LOCK_RETRY_SECONDS,
) -> None:
    """Acquire the first-byte Windows lock, retrying until it is available.

    ``msvcrt.LK_LOCK`` only retries a fixed number of times before raising.
    Use the non-blocking operation in our own retry loop so contention never
    turns an otherwise valid operation into a spurious failure.
    """
    if locking_api is None:
        import msvcrt as locking_api

    while True:
        file_obj.seek(0)
        try:
            locking_api.locking(file_obj.fileno(), locking_api.LK_NBLCK, 1)
            return
        except OSError as exc:
            if (
                exc.errno not in _WINDOWS_LOCK_RETRY_ERRNOS
                and getattr(exc, "winerror", None) not in _WINDOWS_LOCK_RETRY_WINERRORS
            ):
                raise
            time.sleep(retry_interval)


def unlock_windows(file_obj: Any, *, locking_api: Any | None = None) -> None:
    if locking_api is None:
        import msvcrt as locking_api

    file_obj.seek(0)
    locking_api.locking(file_obj.fileno(), locking_api.LK_UNLCK, 1)


@contextmanager
def cross_process_lock(lock_path: Path) -> Iterator[None]:
    """Hold an exclusive, blocking OS-level lock on *lock_path*.

    Blocks until the lock is free rather than failing fast: callers want to
    wait their turn, not error out. The lock file itself stays behind; it
    holds no data.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    f = open(lock_path, "a+b")
    try:
        if sys.platform == "win32":
            # msvcrt locks a byte range; the file needs at least one byte
            # for the region at offset 0 to be lockable.
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                f.write(b"\0")
                f.flush()
            lock_windows_blocking(f)
        else:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if sys.platform == "win32":
                unlock_windows(f)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    finally:
        f.close()


__all__ = ["cross_process_lock", "lock_windows_blocking", "unlock_windows"]
