"""The database goes away and comes back while the worker and an event relay run, by failure mode: a loop ends with the
outage and its work stops; a run cut off in the middle of a write sends the write again or never ends; a run queued
during the outage is not picked up; an event sent just before the outage is lost, or comes again as a new event."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api.engine_host import RunEvents, RunReviews, ThreadLeases
from ops_agents.api.worker import engine_pass, enter_run
from ops_agents.graphs.checkpointer import open_checkpointer
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.events import EventLog
from ops_agents.store.leases import Leases
from ops_agents.store.tenancy import tenant_scope
from ops_engine import default_registry
from ops_engine.ports import Access, EnginePorts, ToolResult
from ops_engine.store import RunStore
from ops_engine.worker import Worker, WorkerHost
from ops_store.background import MemoryHeartbeats
from ops_store.database import open_database
from ops_store.outbox import SEND_LEASE_S, Relay, add, outbox_table
from tests.engine.test_worker import CountingTools, start


class Link:
    """A local port in front of the database. `cut` ends every connection through it and refuses new ones, as a
    restarting server does, for this test alone; `mend` accepts them again."""

    def __init__(self, url: str) -> None:
        self.to = make_url(url)
        self.port = 0
        self.server: asyncio.Server | None = None
        self.open: set[asyncio.StreamWriter] = set()
        self.away = False

    @property
    def url(self) -> str:
        return self.to.set(host="127.0.0.1", port=self.port).render_as_string(hide_password=False)

    async def mend(self) -> None:
        self.away = False
        self.server = await asyncio.start_server(self._join, "127.0.0.1", self.port)
        self.port = self.server.sockets[0].getsockname()[1]

    def cut(self) -> None:
        self.away = True
        if self.server is not None:
            self.server.close()
        for w in self.open:
            w.transport.abort()

    async def _join(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection(self.to.host, self.to.port)
        if self.away:
            # Still being made when `cut` ran, so `cut` could not end it.
            writer.transport.abort()
            up_writer.transport.abort()
            return
        self.open |= {writer, up_writer}

        async def copy(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            try:
                while data := await source.read(65536):
                    sink.write(data)
                    await sink.drain()
            except OSError:
                pass
            finally:
                sink.close()

        await asyncio.gather(copy(reader, up_writer), copy(up_reader, writer))
        self.open -= {writer, up_writer}


@pytest.fixture
async def link(database_url: str) -> AsyncIterator[Link]:
    if not database_url.startswith("postgresql"):
        pytest.skip("the link stands in front of a PostgreSQL server")
    made = Link(database_url)
    await made.mend()
    yield made
    made.cut()


@pytest.fixture
async def direct(database_url: str) -> AsyncIterator[AsyncEngine]:
    """The database past the link: what the test reads and queues while the loops have no database."""
    e = create_async_engine(database_url)
    yield e
    await e.dispose()


async def until(what: str, holds: Callable[[], Awaitable[bool]], *, within: float) -> None:
    end = time.monotonic() + within
    while not await holds():
        assert time.monotonic() < end, f"not within {within:.0f} s: {what}"
        await asyncio.sleep(0.1)


class OutageOnWrite(CountingTools):
    """A write that reaches its system, after which the database is gone before the step can be recorded. The gateway
    keeps its own record of the write, as tools-service does."""

    def __init__(self, link: Link) -> None:
        super().__init__()
        self.link, self.run_id, self.cut_at = link, "", asyncio.Event()

    async def access(self, operation: str) -> Access:
        return "write"

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        result = await super().call(operation, input, key, generation, token)
        if key.startswith(self.run_id) and not self.cut_at.is_set():
            self.link.cut()
            self.cut_at.set()
        return result

    async def find(self, key: str, operation: str) -> ToolResult | None:
        return ToolResult(True, {"id": "C-1"}) if key in self.calls else None


async def test_runs_finish_after_the_database_comes_back_and_a_write_is_sent_once(
    link: Link, direct: AsyncEngine
) -> None:
    tenant, tools, owner = f"t-{uuid4().hex[:8]}", OutageOnWrite(link), f"test-{uuid4().hex[:6]}"
    tools.run_id = cut_off = await start(direct, tenant, {"customerId": "C-1", "amount": 250})
    db, stop = open_database(link.url), asyncio.Event()

    async def status(run_id: str) -> str:
        with tenant_scope(tenant):
            return str((await RunStore(EngineTransactions(direct)).get(run_id) or {}).get("status"))

    async with open_checkpointer(link.url) as saver:
        host = WorkerHost(
            tx=EngineTransactions(db),
            registry=default_registry(),
            ports=EnginePorts(tools=tools, reviews=RunReviews()),
            leases=ThreadLeases(Leases(db, owner=owner, ttl=2.0)),
            events=RunEvents(EventLog(db)),
            checkpointer=saver,
            run_scope=engine_pass,
            owner=owner,
            enter_run=enter_run,
        )
        loop = asyncio.create_task(Worker(host).run_forever(stop, 0.2))
        try:
            await asyncio.wait_for(tools.cut_at.wait(), 20)
            queued = await start(direct, tenant, {"customerId": "C-2", "amount": 5})
            await asyncio.sleep(1.0)
            assert await status(queued) == "queued", "the worker still has a database, so nothing was tested"
            await link.mend()

            async def ended() -> bool:
                return (await status(cut_off), await status(queued)) == ("waiting", "succeeded")

            await until("both runs go on after the outage", ended, within=30)
        finally:
            stop.set()
            await asyncio.wait_for(loop, 20)
            await db.dispose()
    assert [k for k in tools.calls if k.startswith(cut_off)] == [f"{cut_off}:lookup:1:1"], "the write was sent again"


async def test_an_event_sent_just_before_an_outage_comes_again_as_the_same_event(
    link: Link, direct: AsyncEngine
) -> None:
    table = outbox_table(sa.MetaData(), f"outbox_test_{uuid4().hex[:8]}")
    async with direct.begin() as c:
        await c.run_sync(table.create)

    async def emit(key: str) -> None:
        async with direct.begin() as c:
            await add(c, table, tenant_id="acme", team_id="team_a", name="file.deleted", key=key, payload={}, now=1.0)

    db, stop, ahead, got = open_database(link.url), asyncio.Event(), [0.0], list[dict[str, Any]]()

    async def send(event: dict[str, Any]) -> None:
        got.append(event)
        if len(got) == 1:
            link.cut()

    def keys() -> list[str]:
        return [e["body"]["key"] for e in got]

    relay = Relay(db, table, send, clock=lambda: time.time() + ahead[0])
    beats, failed_at = MemoryHeartbeats(), set[float]()
    await emit("before")
    loop = asyncio.create_task(relay.run(stop, key="agents_relay", store=beats, every_s=0.1))
    try:

        async def sent() -> bool:
            return bool(got)

        await until("the first event is sent", sent, within=10)
        await emit("during")

        async def tried_again() -> bool:
            # The first failed pass is the one the cut ended; the next one began with no database.
            failed_at.update(b.last_error_at for b in await beats.read() if b.last_error_at is not None)
            return len(failed_at) >= 2

        await until("the relay tries again during the outage", tried_again, within=10)
        assert keys() == ["before"], "the relay still has a database, so nothing was tested"
        await link.mend()
        ahead[0] = SEND_LEASE_S + 1

        async def recorded() -> bool:
            async with direct.connect() as c:
                unsent = sa.select(sa.func.count()).select_from(table).where(table.c.sent_at.is_(None))
                return not await c.scalar(unsent)

        await until("both events are recorded as sent", recorded, within=20)
    finally:
        stop.set()
        await asyncio.wait_for(loop, 20)
        await db.dispose()
        async with direct.begin() as c:
            await c.run_sync(table.drop)
    assert sorted(keys()) == ["before", "before", "during"], keys()
    again = [e for e in got if e["body"]["key"] == "before"]
    assert again[0] == again[1], "the receiver dedupes on the event, so the second one has to equal the first"
