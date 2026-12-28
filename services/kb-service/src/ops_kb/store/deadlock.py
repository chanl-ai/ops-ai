"""Running a write again when SQL Server ended its transaction to break a deadlock.

A delete of pieces cascades to their units, words and vectors under key-range locks, so it and an insert into those
tables can each hold a range the other waits for, whichever documents they are of and in whatever order rows are
taken. SQL Server then rolls one of the two back whole (error 1205) and expects its caller to send it again."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from contextvars import ContextVar
from functools import wraps
from typing import Any

from sqlalchemy.exc import DBAPIError

from ops_service_kit.logging import get_logger
from ops_store.retry import jittered

logger = get_logger(__name__)

# The span each wait before a rerun is drawn over, in seconds: two reruns, so three tries.
WAITS_S = (0.2, 0.8)

# The task whose write is being run, so a write inside it leaves the rerun to it. A gathered branch copies the
# context but is another task with its own transaction, so it reruns its own.
_running: ContextVar[asyncio.Task[Any] | None] = ContextVar("kb_rerun_as_victim", default=None)


def _was_the_victim(e: DBAPIError) -> bool:
    """SQLSTATE 40001 with error 1205. PostgreSQL's driver has no such pair."""
    args = e.orig.args if e.orig is not None else ()
    return len(args) > 1 and args[0] == "40001" and "(1205)" in str(args[1])


def rerun_as_victim[**P, T](write: Callable[P, Coroutine[Any, Any, T]]) -> Callable[P, Coroutine[Any, Any, T]]:
    """For a write that opens its own transaction and does nothing outside the database in it: no file, no call to
    another service or a model, no change to its arguments. Only the outermost such write runs again: one inside it
    lost what the outer one wrote before. Inside a plain `request_transaction` the rerun sends nothing, because the
    transaction refuses it (`RequestTransactionFailed`)."""

    @wraps(write)
    async def run(*args: P.args, **kwargs: P.kwargs) -> T:
        task = asyncio.current_task()
        if _running.get() is task:
            return await write(*args, **kwargs)
        token = _running.set(task)
        try:
            for wait in WAITS_S:
                try:
                    return await write(*args, **kwargs)
                except DBAPIError as e:
                    if not _was_the_victim(e):
                        raise
                    logger.warning("kb_deadlock_rerun", write=write.__qualname__)
                await asyncio.sleep(jittered(wait))
            return await write(*args, **kwargs)
        finally:
            _running.reset(token)

    return run
