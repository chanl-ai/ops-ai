"""The saved sign-in file, shared by every program that uses it: one writer at a time, and a finished file moved into
place. The lock is `<saved file>.lock`, created exclusively. The TypeScript SDK (sdk/typescript/src/profile.ts) takes
the same lock the same way, so change the two together."""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path

LOCK_STALE_S = 30.0  # a lock this old was left by a dead program; the same as LOCK_STALE_MS in profile.ts
LOCK_WAIT_S = 45.0  # longer than LOCK_STALE_S, so a waiter outlasts a dead holder; LOCK_WAIT_MS in profile.ts
LOCK_POLL_S = 0.05


def real_path(path: Path) -> Path:
    """The file itself when `path` is a link to it, so a move replaces the file and leaves the link."""
    return path.resolve() if path.is_symlink() else path


def _create(path: Path, text: str) -> bool:
    """Makes `path` holding `text`, readable by its owner only from the start; False when it is already there."""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    except PermissionError:
        # Windows answers this for a file another program is in the middle of removing.
        if os.name == "nt":
            return False
        raise
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return True


def _stale(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime > LOCK_STALE_S
    except FileNotFoundError:
        return False


def _remove_stale(lock: Path) -> None:
    """Removes a stale lock while holding `<lock>.takeover`: two waiters that both saw it stale must not have the
    second remove the lock the first has just made."""
    guard = lock.with_name(lock.name + ".takeover")
    if _create(guard, str(os.getpid())):
        try:
            if _stale(lock):
                lock.unlink(missing_ok=True)
        finally:
            guard.unlink(missing_ok=True)
    elif _stale(guard):
        guard.unlink(missing_ok=True)


def _try_lock(lock: Path, mark: str) -> bool:
    if _create(lock, mark):
        return True
    if _stale(lock):
        _remove_stale(lock)
    return False


def _unlock(lock: Path, mark: str) -> None:
    # Only our own: a program stalled past LOCK_STALE_S finds another's lock here.
    with suppress(FileNotFoundError):
        if lock.read_text(encoding="utf-8") == mark:
            lock.unlink()


def _start(path: Path) -> tuple[Path, str, float]:
    path = real_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mark = f"{os.getpid()} {secrets.token_hex(8)}"
    return path.with_name(path.name + ".lock"), mark, time.monotonic() + LOCK_WAIT_S


def _gave_up(lock: Path) -> TimeoutError:
    return TimeoutError(
        f"Another program still holds {lock} after {LOCK_WAIT_S:.0f} seconds. "
        "If none is using this sign-in, delete that file."
    )


@contextmanager
def file_lock(path: Path) -> Generator[None]:
    """Holds the lock beside `path`. Not re-entrant."""
    lock, mark, deadline = _start(path)
    while not _try_lock(lock, mark):
        if time.monotonic() > deadline:
            raise _gave_up(lock)
        time.sleep(LOCK_POLL_S)
    try:
        yield
    finally:
        _unlock(lock, mark)


@asynccontextmanager
async def async_file_lock(path: Path) -> AsyncGenerator[None]:
    """`file_lock` that waits without blocking the event loop. It polls on the loop rather than in a thread, so a
    cancelled task cannot leave a thread behind that takes the lock later."""
    lock, mark, deadline = _start(path)
    while not _try_lock(lock, mark):
        if time.monotonic() > deadline:
            raise _gave_up(lock)
        await asyncio.sleep(LOCK_POLL_S)
    try:
        yield
    finally:
        _unlock(lock, mark)


def write_private(path: Path, text: str) -> None:
    """Replaces `path` with `text` in one move: a temporary file beside it, mode 600 from the start. A write that stops
    part way leaves `path` as it was."""
    path = real_path(path)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        _create(tmp, text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
