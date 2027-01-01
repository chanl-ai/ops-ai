"""Approvals of one step given at the same moment, on PostgreSQL and SQL Server: two people each count only their own,
so the step never goes on, and one person's second approval fails on the row's key. Also which approvals count: those
of this input, given since the step was asked."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from ops_agents.api.chat_threads import update_meta
from ops_agents.store.graphs import TOOLS_ALLOWED, GraphStore
from ops_agents.store.reviews import ReviewStore, review_approvals
from ops_agents.store.tenancy import tenant_scope
from ops_service_kit.errors import Conflict
from ops_service_kit.settings import Settings
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema

ROOT = Path(__file__).resolve().parents[2]
ANA, BEN = "ana@bank.test", "ben@bank.test"
# How long the first writer waits for the second. The second never comes while the first holds the step, so each test
# lasts this long; a second writer slower than this would let a missing lock pass.
WAIT_SECONDS = 3


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
        yield Settings().database_url
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as u:
        if u is None:
            pytest.skip(NO_SQL_SERVER)
        yield u


@pytest.fixture
async def engine(url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(url)
    yield e
    await e.dispose()


@pytest.fixture
def both_reach(monkeypatch: pytest.MonkeyPatch) -> Callable[[type[sa.Delete | sa.Insert]], None]:
    """Holds each of the first two approvals after its statement of the kind given until both have run it."""

    def hold(kind: type[sa.Delete | sa.Insert]) -> None:
        execute = AsyncConnection.execute
        both = asyncio.Event()
        reached = 0

        async def run_then_wait(self: AsyncConnection, statement: Any, *args: Any, **kw: Any) -> Any:
            nonlocal reached
            done = await execute(self, statement, *args, **kw)
            if isinstance(statement, kind) and statement.table is review_approvals:
                reached += 1
                if reached == 2:
                    both.set()
                with suppress(TimeoutError):
                    await asyncio.wait_for(both.wait(), WAIT_SECONDS)
            return done

        monkeypatch.setattr(AsyncConnection, "execute", run_then_wait)

    return hold


async def approve_at_once(engine: AsyncEngine, *people: str, needed: int) -> list[list[str] | None]:
    store, run = ReviewStore(engine), f"run_{uuid4().hex[:12]}"
    with tenant_scope(f"t-{uuid4().hex[:8]}"):
        return await asyncio.gather(
            *(store.approve(run, "pay", p, "hash", needed=needed, team_id="team_ops") for p in people)
        )


async def test_the_later_of_two_people_sees_both_approvals(
    engine: AsyncEngine, both_reach: Callable[[type[sa.Delete | sa.Insert]], None]
) -> None:
    both_reach(sa.Insert)
    found = await approve_at_once(engine, ANA, BEN, needed=2)
    assert sorted(len(f or []) for f in found) == [1, 2]
    assert {ANA, BEN} in [set(f or []) for f in found]


@pytest.mark.parametrize(("needed", "second"), [(1, [ANA]), (2, None)], ids=["one-needed", "two-needed"])
async def test_one_person_approving_twice_counts_once(
    engine: AsyncEngine,
    both_reach: Callable[[type[sa.Delete | sa.Insert]], None],
    needed: int,
    second: list[str] | None,
) -> None:
    both_reach(sa.Delete)
    found = await approve_at_once(engine, ANA, ANA, needed=needed)
    assert [ANA] in found
    assert found.count(second) == (1 if needed > 1 else 2)


@pytest.mark.parametrize("other", ["approves", "switches"])
async def test_a_person_who_switches_while_another_answers_counts_for_one_choice(
    engine: AsyncEngine, both_reach: Callable[[type[sa.Delete | sa.Insert]], None], other: str
) -> None:
    """Ana goes from one choice to the other while Ben approves the first, or crosses hers from the second."""
    store, run, calls = ReviewStore(engine), f"run_{uuid4().hex[:12]}", ("hold", "note")

    async def approve(step: str, who: str) -> list[str] | None:
        return await store.approve(run, step, who, step, needed=2, team_id="team_ops", review=run, others=calls)

    with tenant_scope(f"t-{uuid4().hex[:8]}"):
        await approve("hold", ANA)
        if other == "switches":
            await approve("note", BEN)
        both_reach(sa.Delete)
        both = asyncio.gather(approve("note", ANA), approve("hold", BEN), return_exceptions=True)
        found = await asyncio.wait_for(both, 30)
        kept = await store.approvals_by_step(run)
    # An answer after the other's completed the review is refused; each person is counted on one call in either order.
    complete = [f for f in found if isinstance(f, list) and len(f) == 2]
    people = [who for by in kept.values() for who in by]
    assert all(isinstance(f, list | Conflict) for f in found), found
    assert len(set(people)) == len(people), (found, kept)
    assert len(complete) == sum(len(by) == 2 for by in kept.values()), (found, kept)
    assert other == "approves" or len(complete) == 1, (found, kept)


async def test_an_approval_of_another_input_does_not_count(engine: AsyncEngine) -> None:
    store, run = ReviewStore(engine), f"run_{uuid4().hex[:12]}"
    with tenant_scope(f"t-{uuid4().hex[:8]}"):
        await store.approve(run, "pay", ANA, "first draft", needed=2, team_id="team_ops")
        assert await store.approve(run, "pay", BEN, "second draft", needed=2, team_id="team_ops") == [BEN]


async def test_only_approvals_given_since_the_step_was_asked_count(engine: AsyncEngine) -> None:
    store, run = ReviewStore(engine), f"run_{uuid4().hex[:12]}"
    with tenant_scope(f"t-{uuid4().hex[:8]}"):
        await store.approve(run, "pay", ANA, "hash", needed=2, team_id="team_ops")
        asked_at = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
        found = await store.approve(run, "pay", BEN, "hash", needed=2, team_id="team_ops", asked_at=asked_at)
        assert found == [BEN]
        both = await store.approve(run, "pay", ANA, "hash", needed=2, team_id="team_ops", asked_at=asked_at)
        assert set(both or []) == {ANA, BEN}


@pytest.mark.parametrize("other", ["allow", "chat_write"])
async def test_two_writes_of_a_threads_meta_at_the_same_moment_are_both_kept(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    store, thread = GraphStore(engine), f"th_{uuid4().hex[:12]}"
    execute = AsyncConnection.execute
    both = asyncio.Event()
    reached = 0

    async def read_then_wait(self: AsyncConnection, statement: Any, *args: Any, **kw: Any) -> Any:
        nonlocal reached
        done = await execute(self, statement, *args, **kw)
        if isinstance(statement, sa.Select) and [c.name for c in statement.selected_columns] == ["meta"]:
            reached += 1
            if reached == 2:
                both.set()
            with suppress(TimeoutError):
                await asyncio.wait_for(both.wait(), WAIT_SECONDS)
        return done

    with tenant_scope(f"t-{uuid4().hex[:8]}"):
        await store.create_thread(thread, "agent_wrapper", {}, "team_ops", "2026-01-01T00:00:00Z")
        with monkeypatch.context() as m:
            m.setattr(AsyncConnection, "execute", read_then_wait)
            now = "2026-01-01T00:00:01Z"
            rt: Any = SimpleNamespace(graph_store=store)
            second = (
                store.allow_tool(thread, "close_record", now=now)
                if other == "allow"
                else update_meta(rt, thread, lastMessageAt=now)
            )
            await asyncio.gather(store.allow_tool(thread, "open_record", now=now), second)
        row = await store.thread_row(thread)
    assert row is not None
    meta: Any = row.meta_object()
    kept = ["close_record", "open_record"] if other == "allow" else ["open_record"]
    assert sorted(meta[TOOLS_ALLOWED]) == kept, meta
    assert other == "allow" or meta["lastMessageAt"] == now, meta
