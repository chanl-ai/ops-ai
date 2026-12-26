"""The saved sign-in file, shared by every program that uses it: one writer at a time, and a finished file moved into
place. The lock is `<saved file>.lock`, created exclusively. Where the folder or the file allows neither (a folder that
takes no new file, one file mounted on its own), the file is written in place instead. The TypeScript SDK
(sdk/typescript/src/profile.ts) does the same the same way, so change the two together."""

from __future__ import annotations

import asyncio
import errno
import os
import re
import secrets
import time
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager, suppress
from functools import partial
from pathlib import Path

LOCK_STALE_S = 30.0  # a lock this old was left by a dead program; the same as LOCK_STALE_MS in profile.ts
LOCK_WAIT_S = 45.0  # longer than LOCK_STALE_S, so a waiter outlasts a dead holder; LOCK_WAIT_MS in profile.ts
LOCK_POLL_S = 0.05
# What a folder that takes no new file answers, and what a move onto a file that cannot be moved over answers.
NO_NEW_FILE = (errno.EACCES, errno.EPERM, errno.EROFS)
NO_MOVE = (*NO_NEW_FILE, errno.EBUSY)
# The names both SDKs give the file they move into place: 16 hex digits here, a UUID in profile.ts.
LEFTOVER = r"\.(?:[0-9a-f]{16}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.tmp"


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


def _holds(lock: Path, mark: str) -> bool:
    try:
        return lock.read_text(encoding="utf-8") == mark
    except FileNotFoundError:
        return False


def _unlock(lock: Path, mark: str) -> None:
    # Only our own: a program stalled past LOCK_STALE_S finds another's lock here.
    if _holds(lock, mark):
        lock.unlink(missing_ok=True)


def _cannot_lock(path: Path, exc: OSError) -> bool:
    """A saved file that is there, in a folder where no lock can be made: it is used without one."""
    return exc.errno in NO_NEW_FILE and real_path(path).exists()


def _unlocked() -> bool:
    return True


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
def file_lock(path: Path) -> Generator[Callable[[], bool]]:
    """Holds the lock beside `path`. Not re-entrant. Gives a check that the lock is still this holder's: a holder
    stalled past LOCK_STALE_S may have had it taken over, and must not write then."""
    lock, mark, deadline = _start(path)
    held: Callable[[], bool] = partial(_holds, lock, mark)
    try:
        while not _try_lock(lock, mark):
            if time.monotonic() > deadline:
                raise _gave_up(lock)
            time.sleep(LOCK_POLL_S)
    except OSError as exc:
        if not _cannot_lock(path, exc):
            raise
        held = _unlocked
    try:
        yield held
    finally:
        if held is not _unlocked:
            _unlock(lock, mark)


@asynccontextmanager
async def async_file_lock(path: Path) -> AsyncGenerator[Callable[[], bool]]:
    """`file_lock` that waits without blocking the event loop. It polls on the loop rather than in a thread, so a
    cancelled task cannot leave a thread behind that takes the lock later."""
    lock, mark, deadline = _start(path)
    held: Callable[[], bool] = partial(_holds, lock, mark)
    try:
        while not _try_lock(lock, mark):
            if time.monotonic() > deadline:
                raise _gave_up(lock)
            await asyncio.sleep(LOCK_POLL_S)
    except OSError as exc:
        if not _cannot_lock(path, exc):
            raise
        held = _unlocked
    try:
        yield held
    finally:
        if held is not _unlocked:
            _unlock(lock, mark)


def remove_leftovers(path: Path) -> None:
    """Removes the files a program killed between writing and moving left beside `path`; each holds tokens. The caller
    holds `file_lock(path)`, so none of them is still being written."""
    path = real_path(path)
    name = re.compile(re.escape(path.name) + LEFTOVER)
    with suppress(OSError):  # a folder that cannot be listed
        for other in path.parent.iterdir():
            if name.fullmatch(other.name):
                with suppress(OSError):
                    other.unlink()


def _write_in_place(path: Path, text: str) -> None:
    """Only where no file can be moved over `path`: a write cut short here can leave it broken."""
    with path.open("r+", encoding="utf-8") as f:
        f.write(text)
        f.truncate()
        f.flush()
        os.fsync(f.fileno())
    # After the write, so a file made read-only is left as it is; one another user owns keeps its mode.
    with suppress(OSError):
        path.chmod(0o600)


def write_private(path: Path, text: str) -> None:
    """Replaces `path` with `text` in one move: a temporary file beside it, mode 600 from the start. A write that stops
    part way leaves `path` as it was. Where no file can be made beside it or moved over it, writes it in place."""
    path = real_path(path)
    remove_leftovers(path)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        _create(tmp, text)
        os.replace(tmp, path)
    except OSError as exc:
        if exc.errno not in NO_MOVE or not path.exists():
            raise
        _write_in_place(path, text)
    finally:
        with suppress(OSError):
            tmp.unlink()
