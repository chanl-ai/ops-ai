"""When a search last returned each document: what the clean-up list counts Unused from. Recorded after the
search has answered, and at most once a day for a document, so a search costs one conditional update."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

from ops_service_kit.logging import get_logger

from .store.knowledge import KnowledgeStore

log = get_logger(__name__)

# The writes still running, held so they are not collected, and so a test or a shutdown can wait for them.
pending: set[asyncio.Task[None]] = set()


def record(store: KnowledgeStore, tenant: str, item_ids: Iterable[str]) -> None:
    if ids := sorted(set(item_ids)):
        task = asyncio.create_task(_write(store, tenant, ids))
        pending.add(task)
        task.add_done_callback(pending.discard)


async def settled() -> None:
    await asyncio.gather(*pending)


async def _write(store: KnowledgeStore, tenant: str, ids: list[str]) -> None:
    try:
        await store.stamp_used(tenant, ids)
    except Exception:  # the answer has gone; a missed stamp is retried by the next search that returns the document
        log.warning("kb.usage_not_recorded", documents=len(ids), exc_info=True)
