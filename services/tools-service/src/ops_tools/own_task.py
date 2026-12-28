"""Work a request awaits that commits on its own, before the request ends."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable


async def in_own_task(work: Callable[[], Awaitable[None]]) -> None:
    """`work()`, awaited in a task of its own: what it saves is committed when this returns, not held in the
    transaction the caller's request has open (`ops_store.isolation`), so a request that fails later does not undo it.
    Call it before the request writes a row `work` writes too: `work` would wait for its own caller."""
    failed: list[Exception] = []

    async def carried() -> None:
        try:
            await work()
        except Exception as e:  # raised below as it was, not in the group's ExceptionGroup
            failed.append(e)

    async with asyncio.TaskGroup() as group:
        group.create_task(carried())
    if failed:
        raise failed[0]
