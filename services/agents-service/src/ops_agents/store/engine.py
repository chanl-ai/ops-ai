"""The workflow runner's door to this service's tenancy: ops_engine's stores run their statements through these
transactions, so engine rows get the same forced row-level security as the run tables (store/tenancy.py). The
system transaction serves one statement: the worker claiming a work row (ops_engine.store.work)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_store.database import open_database
from ops_store.dialect import locked
from ops_store.team_scope import team_visible

from .graphs import graph_threads
from .leases import check_fence
from .tenancy import RuntimeStore, current_tenant

__all__ = ["AsyncConnection", "AsyncEngine", "DatabaseError", "DatabaseUnreachable", "EngineTransactions", "connect"]

# What a statement on the runner's tables raises on a database not yet migrated to them (or any driver error).
DatabaseError = DBAPIError
# The database out of reach (down, restarting, the connection dropped), as against a statement it refused.
DatabaseUnreachable = (OperationalError, InterfaceError)


def connect(database_url: str) -> AsyncEngine:
    """The worker process's database engine."""
    return open_database(database_url)


class EngineTransactions(RuntimeStore):
    """ops_engine's port: `tenant_tx()` is the base's `tx()`, and the base's `system_tx(reason)` serves the worker's
    claim of engine_work and the listener's live workflows, before the row's tenant is known; the migrations grant
    nothing else. The reason is ops_engine's."""

    def tenant(self) -> str:
        return current_tenant()

    def tenant_tx(self) -> AbstractAsyncContextManager[AsyncConnection]:
        return self.tx()

    async def check_fence(self, conn: AsyncConnection, thread_id: str, generation: int | None) -> None:
        await check_fence(conn, thread_id, generation)

    @asynccontextmanager
    async def holding_thread(self, thread_id: str) -> AsyncGenerator[EngineTransactions]:
        """One short transaction that holds `thread_id`'s row from its first statement, as the engine's port: every
        `tenant_tx()` of the port it yields is this transaction, so a check and the write that follows it are one
        change, and a second caller for the same thread waits here until it commits. Nothing slow belongs inside:
        the row is the one a turn's own writes take (`GraphStore.merge_meta` with `lock`), and this takes no other
        thread's row, so the order is always the thread first, then the engine's rows."""
        async with self.tx() as conn:
            held = sa.select(graph_threads.c.id).where(graph_threads.c.id == thread_id, team_visible(graph_threads))
            await conn.execute(locked(held, graph_threads))
            yield _Within(self.engine, conn)


class _Within(EngineTransactions):
    """The engine's port inside one open transaction (`EngineTransactions.holding_thread`)."""

    def __init__(self, engine: AsyncEngine, conn: AsyncConnection) -> None:
        super().__init__(engine)
        self._conn = conn

    @asynccontextmanager
    async def _same(self) -> AsyncGenerator[AsyncConnection]:
        yield self._conn

    def tenant_tx(self) -> AbstractAsyncContextManager[AsyncConnection]:
        return self._same()
