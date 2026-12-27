"""Cross-platform advisory file locking for the V2 machine-memory layer.

``fcntl`` does not exist on Windows, so importing it there kills the whole daily-log pipeline at
module load. Locking a single byte at offset 0 is enough on Windows: these are advisory locks
between our own processes, not a general file-range API.
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
import time
from typing import IO, Any, Iterator

# Windows LK_LOCK gives up after ~10s. A blocking waiter retries until this
# ceiling so a wedged peer cannot hang a hook forever. TimeoutError subclasses
# OSError, so the engine's existing handlers already catch it.
BLOCKING_TIMEOUT_SECONDS = 600.0
_RETRY_SECONDS = 0.5

if sys.platform == "win32":  # pragma: no cover - platform branch
    import msvcrt

    _BLOCK, _TRY, _UNLOCK = msvcrt.LK_LOCK, msvcrt.LK_NBLCK, msvcrt.LK_UNLCK

    def _lock(handle: IO[Any], mode: int) -> bool:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), mode, 1)
            return True
        except OSError:
            return False

    def detached_kwargs() -> dict[str, Any]:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
        flags |= getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        return {"creationflags": flags}

else:
    import fcntl

    _BLOCK, _TRY, _UNLOCK = fcntl.LOCK_EX, fcntl.LOCK_EX | fcntl.LOCK_NB, fcntl.LOCK_UN

    def _lock(handle: IO[Any], mode: int) -> bool:
        try:
            fcntl.flock(handle.fileno(), mode)
            return True
        except OSError:
            return False

    def detached_kwargs() -> dict[str, Any]:
        return {"start_new_session": True}


def acquire(handle: IO[Any], blocking: bool = True) -> bool:
    """Take an exclusive advisory lock. Returns False only when non-blocking."""
    if not blocking:
        return _lock(handle, _TRY)
    if _lock(handle, _BLOCK):
        return True
    deadline = time.monotonic() + BLOCKING_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        time.sleep(_RETRY_SECONDS)
        if _lock(handle, _BLOCK):
            return True
    raise TimeoutError("lock-wait-timeout")


@contextlib.contextmanager
def exclusive(handle: IO[Any], blocking: bool = True) -> Iterator[bool]:
    """Context manager wrapper around :func:`acquire`."""
    held = acquire(handle, blocking)
    try:
        yield held
    finally:
        if held:
            _lock(handle, _UNLOCK)
