"""Which reply the thread read calls running, by failure mode: a reply whose process died goes on reading as running
for good once the person has sent the next message, and a page reloaded in the instant a reply ends is shown no
reply, or a stopped one, because the read saw the reply's frames before it ended and its run after."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest
from httpx import AsyncClient

from ops_agents.api.deps import Runtime
from ops_agents.store.events import EventLog
from ops_agents.store.graphs import GraphStore
from ops_agents.store.leases import thread_leases
from ops_agents.store.tenancy import tenant_scope
from ops_service_kit.ids import now_iso
from tests.api.test_chat_budget import OWNER
from tests.api.test_chat_route_pins import ANSWER
from tests.api.test_chat_turn_stream import (
    QUESTION,
    _held_reply,  # pyright: ignore[reportPrivateUsage]
    _messages,  # pyright: ignore[reportPrivateUsage]
    _start,  # pyright: ignore[reportPrivateUsage]
    _turn,  # pyright: ignore[reportPrivateUsage]
)
from tests.api.test_leases import until
from tests.model_gateway import platform_through_gateway

DEAD = "run_died"


def _runtime(client: AsyncClient) -> Runtime:
    return cast(Runtime, cast(Any, client)._transport.app.state.runtime)


async def _die_mid_reply(rt: Runtime, tid: str) -> None:
    """A reply as its process leaves it when it dies while writing: the run recorded and still running, the thread's
    lease taken, never let go, and past its expiry."""
    store, leases = rt.graph_store, rt.leases
    assert store is not None and leases is not None
    generation = await leases.acquire(tid, DEAD)
    asked = {"message": QUESTION, "user_message_id": "m_died"}
    with tenant_scope("local"):
        assert await store.start_run(DEAD, tid, "input", now_iso(), {"input": asked}, generation=generation)
    async with rt.db.begin() as c:
        await c.execute(thread_leases.update().where(thread_leases.c.thread_id == tid).values(expires_at=1.0))
    assert [x.run_id for x in await leases.expired() if x.thread_id == tid] == [DEAD], "the lease has not lapsed"


async def test_a_reply_whose_process_died_stops_reading_as_running_once_the_next_message_is_answered(
    database_url: str,
) -> None:
    async with platform_through_gateway(database_url) as client:
        tid = await _start(client, OWNER)
        await _turn(client, tid, OWNER, {"message": {"content": QUESTION}})
        await _die_mid_reply(_runtime(client), tid)
        before = await _messages(client, tid)
        assert [m.get("runId") for m in before if m.get("running")] == [DEAD], before
        frames = await _turn(client, tid, OWNER, {"message": {"content": QUESTION}})
        assert frames[-1]["event"] == "chat.done", [f["event"] for f in frames]
        after = await _messages(client, tid)
        assert after[-1]["content"] == ANSWER, after[-1]
        assert [m.get("runId") for m in after if m.get("running")] == [], "the dead reply still reads as running"


async def test_a_thread_read_in_the_instant_a_reply_ends_shows_the_finished_reply(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _held_reply(database_url) as (client, held, tid, run):
        leases = _runtime(client).leases
        assert leases is not None
        ended = False

        async def let_go() -> bool:
            return await leases.held(tid) is None

        def ending_after(read: Any) -> Any:
            """`read`, and once the first of the thread read's two reads has returned, the reply ends: its last frame
            is logged, its run closed and its thread let go before the other read starts."""

            async def then_ends(*args: Any, **kw: Any) -> Any:
                nonlocal ended
                got = await read(*args, **kw)
                if not ended:
                    ended = True
                    held.go.set()
                    await until(let_go, 60)
                return got

            return then_ends

        monkeypatch.setattr(EventLog, "for_threads", ending_after(EventLog.for_threads))
        monkeypatch.setattr(GraphStore, "runs", ending_after(GraphStore.runs))
        read = await asyncio.wait_for(_messages(client, tid), 90)
        monkeypatch.undo()
        assert ended, "the thread read made neither of its two reads"
        last = read[-1]
        assert last.get("runId") == run and last["role"] == "assistant", (
            f"the reply that just ended is not shown: {last}"
        )
        assert last["content"] == ANSWER and not last.get("stopped") and not last.get("running"), last
        # What the next read shows: the instant changed nothing about the reply.
        assert last == (await _messages(client, tid))[-1]
