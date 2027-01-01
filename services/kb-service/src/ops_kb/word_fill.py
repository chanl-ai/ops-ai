"""The background pass that writes the words of units stored without them. On SQL Server, whose word search reads
kb_unit_words, those are the units stored before the table; on PostgreSQL every unit, and only where `kb_word_table` is
on, since nothing reads the table there."""

from __future__ import annotations

import asyncio

from ops_service_kit.settings import Settings
from ops_store import background, isolation

from .store import KnowledgeStore
from .store.unit_words import UnitWordStore

# Units split in one transaction, and in one pass for one tenant before the next tenant has a turn.
BATCH = 200
PASS_LIMIT = 10_000
FIND_UNSPLIT = "background process: the word fill reads each tenant's index units that have no words yet"


async def fill_all(store: KnowledgeStore, unit_words: UnitWordStore) -> int:
    """One pass over every tenant; the number of units split, none where the database keeps no word table."""
    if store.engine.dialect.name != "mssql" and not Settings().kb_word_table:
        return 0
    total = 0
    for tenant in await store.tenants():
        with isolation.tenant_wide(FIND_UNSPLIT, tenant_id=tenant):
            done = 0
            while done < PASS_LIMIT and (filled := await unit_words.fill(tenant, limit=BATCH)):
                done += filled
        total += done
    return total


async def keep_filling(store: KnowledgeStore, unit_words: UnitWordStore, stop: asyncio.Event) -> None:
    """Until `stop`; a failed pass shows in /health/background and is tried again at the next."""

    async def once() -> int:
        return await fill_all(store, unit_words)

    await background.run("kb_words", once, stop=stop, store=background.LOCAL)
