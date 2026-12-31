"""The words added to a running reply, as stored, by failure mode: words are stored for another person's or workspace's
reply, for one that is not running, or at any length."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.store.graphs import GraphStore
from ops_agents.store.leases import Leases
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_agents.store.waiting_words import ReplyRun, WaitingWords
from ops_service_kit.http import Json
from ops_service_kit.ids import now_iso
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema

VERA = "vera@harborpine.example"
OMAR = "omar@harborpine.example"


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


@pytest.fixture
async def engine(url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(url)
    yield e
    await e.dispose()


async def running_reply(
    db: AsyncEngine, *, kind: str = "input", turn: str | None = None, asker: str = VERA, takes: bool = True
) -> ReplyRun:
    """Vera's conversation with a reply `asker` asked for, written by its second holder: generation 1 is a server that
    lost it."""
    store, leases = GraphStore(db), Leases(db, owner="here", ttl=600.0)
    tid, run = f"th_{uuid4().hex[:10]}", f"run_{uuid4().hex[:10]}"
    with tenant_scope(LOCAL_TENANT):
        await store.create_thread(tid, "agent_wrapper", {"chat": True, "ownerEmail": VERA}, "team_ops", now_iso())
        await leases.acquire(tid, "run_before")
        await leases.release(tid, "run_before")
        generation = await leases.acquire(tid, run)
        given: Json = {"message": "Hello", "asker": asker, **({"takes_words": True} if takes else {})}
        journal: Json = {"input": given, **({"turn": turn} if turn else {})}
        assert await store.start_run(run, tid, kind, now_iso(), journal, generation=generation)
    assert generation == 2, generation
    return ReplyRun(tid, run, generation)


async def next_run(db: AsyncEngine, reply: ReplyRun, kind: str, **journal: str) -> ReplyRun:
    """The conversation's next run, once the run `reply` has ended."""
    store, leases, run = GraphStore(db), Leases(db, owner="here", ttl=600.0), f"run_{uuid4().hex[:10]}"
    await store.finish_run(reply.run_id, "done", [], now_iso(), generation=reply.generation)
    await leases.release(reply.thread_id, reply.run_id)
    generation = await leases.acquire(reply.thread_id, run)
    given: Json = {"message": "Hello", "asker": VERA, "takes_words": True}
    recorded: Json = dict(journal) if kind in ("recovery", "resume") else {"input": given, **journal}
    assert await store.start_run(run, reply.thread_id, kind, now_iso(), recorded, generation=generation)
    return ReplyRun(reply.thread_id, run, generation)


async def _add(db: AsyncEngine, reply: ReplyRun, words_id: str, text: str, *, sender: str = VERA) -> str:
    return await WaitingWords(db).add(reply.thread_id, words_id, text, sender=sender)


async def test_words_are_stored_only_for_the_persons_own_running_reply(engine: AsyncEngine) -> None:
    reply, ended = await running_reply(engine), await running_reply(engine)
    teammates, takes_none = await running_reply(engine, asker=OMAR), await running_reply(engine, takes=False)
    paused, lost, failed = [await running_reply(engine) for _ in range(3)]
    omars_paused = await running_reply(engine, asker=OMAR)
    with tenant_scope(LOCAL_TENANT):
        await GraphStore(engine).finish_run(ended.run_id, "done", [], now_iso(), generation=ended.generation)
        await Leases(engine, owner="here", ttl=600.0).release(ended.thread_id, ended.run_id)
        got = {
            "as long as it may be": await _add(engine, reply, "w1", "x" * 8000),
            "one character more": await _add(engine, reply, "w2", "x" * 8001),
            "another person": await _add(engine, reply, "w3", "In euros", sender=OMAR),
            "in her chat, asked by a teammate": await _add(engine, teammates, "w3", "In euros"),
            "the teammate who asked": await _add(engine, teammates, "w4", "In euros", sender=OMAR),
            "no reply running": await _add(engine, ended, "w4", "In euros"),
            "a reply that takes no words": await _add(engine, takes_none, "w5", "In euros"),
            "a reply another server took over": await _add(
                engine, await next_run(engine, lost, "recovery", recovers=lost.run_id), "w5", "In euros"
            ),
            "a reply written again": await _add(
                engine,
                await next_run(engine, failed, "retry", retries=failed.run_id, turn=failed.run_id),
                "w5",
                "In euros",
            ),
            "a reply going on after an approval": await _add(
                engine, await next_run(engine, paused, "resume", resume="approved"), "w5", "In euros"
            ),
            "a teammate's, going on after an approval": await _add(
                engine, await next_run(engine, omars_paused, "resume", resume="approved"), "w5", "In euros"
            ),
            "no such conversation": await _add(engine, ReplyRun("th_none", "run_none", 1), "w5", "In euros"),
        }
    with tenant_scope("t-elsewhere"):
        got["another workspace"] = await _add(engine, reply, "w5", "In euros")
    assert got == {
        "as long as it may be": "stored",
        "one character more": "too_long",
        "another person": "not_yours",
        "in her chat, asked by a teammate": "not_yours",
        "the teammate who asked": "not_yours",
        "no reply running": "no_reply_running",
        "a reply that takes no words": "no_reply_running",
        "a reply another server took over": "no_reply_running",
        "a reply written again": "no_reply_running",
        "a reply going on after an approval": "no_reply_running",
        "a teammate's, going on after an approval": "no_reply_running",
        "no such conversation": "not_yours",
        "another workspace": "not_yours",
    }
