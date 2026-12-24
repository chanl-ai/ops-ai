"""When a search last returned each document: what the clean-up list counts Unused from. Recorded after the
search has answered, and at most once a day for a document, so a search costs one conditional update."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

from ops_service_kit.logging import get_logger
from ops_store import background

from .store.knowledge import KnowledgeStore

log = get_logger(__name__)

# One per write still running, so a test can wait for them.
pending: set[asyncio.Future[None]] = set()


async def record(store: KnowledgeStore, tenant: str, item_ids: Iterable[str]) -> None:
    if ids := sorted(set(item_ids)):
        done = asyncio.get_running_loop().create_future()
        pending.add(done)
        done.add_done_callback(pending.discard)
        await background.start(_write(store, tenant, ids, done), key="knowledge_job")


async def settled() -> None:
    async with asyncio.TaskGroup() as group:
        for done in list(pending):
            group.create_task(asyncio.wait([done]))


async def _write(store: KnowledgeStore, tenant: str, ids: list[str], done: asyncio.Future[None]) -> None:
    try:
        await store.stamp_used(tenant, ids)
    except Exception:  # the answer has gone; a missed stamp is retried by the next search that returns the document
        log.warning("kb.usage_not_recorded", documents=len(ids), exc_info=True)
    finally:
        if not done.done():
            done.set_result(None)
