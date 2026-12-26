"""Which reply the thread read calls running, by failure mode: a reply whose process died goes on reading as running
before anyone has taken its conversation over, or for good once the person has sent the next message or answered a
spent budget, or when the takeover could not record its run as crashed, a stop on such a run is accepted though
nothing is left to stop, a page reloaded in the instant a reply ends is shown no reply, or a stopped one, because the
read saw the reply's frames before it ended and its run after, a page reloaded in the instant a message is edited is
shown an empty conversation, and a reply stopped after its process died goes on when it is recovered."""

from __future__ import annotations

import asyncio
from functools import partial
from typing import Any, cast

import pytest
from httpx import AsyncClient

from ops_agents.api.deps import Runtime
from ops_agents.api.sweeper import recover
from ops_agents.api.tenant_tasks import as_thread_tenant
from ops_agents.api.turn_stop import stop_of
from ops_agents.store.events import EventLog
from ops_agents.store.graphs import GraphStore
from ops_agents.store.leases import thread_leases
from ops_agents.store.tenancy import tenant_scope
from ops_service_kit.ids import now_iso
from tests.api.test_chat_budget import OWNER, paused
from tests.api.test_chat_route_pins import ANSWER, HeldModel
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
HALF_WRITTEN = "The daily wire limit is"
LATER = "And for a business account?"

# The app's own sweeper is off: it would recover a reply left dead here before the test's next step.
_platform = partial(platform_through_gateway, sweep_interval_seconds=3600)


def _runtime(client: AsyncClient) -> Runtime:
    return cast(Runtime, cast(Any, client)._transport.app.state.runtime)


async def _writing(rt: Runtime, tid: str) -> None:
    """A reply being written: its run recorded and running, the thread's lease taken and live."""
    store, leases = rt.graph_store, rt.leases
    assert store is not None and leases is not None
    generation = await leases.acquire(tid, DEAD)
    asked = {"message": QUESTION, "user_message_id": "m_died"}
    with tenant_scope("local"):
        assert await store.start_run(DEAD, tid, "input", now_iso(), {"input": asked}, generation=generation)


async def _lapse(rt: Runtime, tid: str) -> None:
    """The reply's process is gone: the lease it never let go is past its expiry."""
    assert rt.leases is not None
    async with rt.db.begin() as c:
        await c.execute(thread_leases.update().where(thread_leases.c.thread_id == tid).values(expires_at=1.0))
    assert [x.run_id for x in await rt.leases.expired() if x.thread_id == tid] == [DEAD], "the lease has not lapsed"


async def _die_mid_reply(rt: Runtime, tid: str) -> None:
    """A reply as its process leaves it when it dies while writing: the run recorded and still running, the thread's
    lease taken, never let go, and past its expiry."""
    await _writing(rt, tid)
    await _lapse(rt, tid)


async def _die_half_written(client: AsyncClient) -> str:
    """A conversation with one answered question whose second reply died after its first words; returns the thread."""
    tid = await _start(client, OWNER)
    await _turn(client, tid, OWNER, {"message": {"content": QUESTION}})
    rt = _runtime(client)
    store = rt.graph_store
    assert store is not None
    await _die_mid_reply(rt, tid)
    with tenant_scope("local"):
        died = await store.run(DEAD)
        assert died is not None
        await EventLog(store.engine).append(
            thread_id=tid, team_id=died.team_id, run_id=DEAD, type_="text", data=HALF_WRITTEN
        )
    return tid


async def _taken_over_unrecorded(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> str:
    """A conversation that went on after a reply died in it, where the takeover could not record the dead run as
    crashed: its run is still stored as running, and the later reply has taken the lease and let it go."""
    tid = await _die_half_written(client)
    rt = _runtime(client)
    store, leases = rt.graph_store, rt.leases
    assert store is not None and leases is not None
    mark_crashed = GraphStore.mark_crashed
    refused: list[str] = []

    async def fails_once(self: GraphStore, run_id: str, now: str, **kw: Any) -> None:
        if not refused:
            refused.append(run_id)
            raise ConnectionError("the database went away")
        await mark_crashed(self, run_id, now, **kw)

    monkeypatch.setattr(GraphStore, "mark_crashed", fails_once)
    frames = await _turn(client, tid, OWNER, {"message": {"content": LATER}})
    assert frames[-1]["event"] == "chat.done", [f["event"] for f in frames]
    assert refused == [DEAD], f"the takeover did not try to record the dead run: {refused}"
    with tenant_scope("local"):
        died = await store.run(DEAD)
    assert died is not None and died.status == "running", died
    assert await leases.held(tid) is None, "the later reply still holds the thread"
    return tid


async def test_a_reply_whose_process_died_stops_reading_as_running_once_the_next_message_is_answered(
    database_url: str,
) -> None:
    async with _platform(database_url) as client:
        tid = await _start(client, OWNER)
        await _turn(client, tid, OWNER, {"message": {"content": QUESTION}})
        rt = _runtime(client)
        await _writing(rt, tid)
        before = await _messages(client, tid)
        assert [m.get("runId") for m in before if m.get("running")] == [DEAD], before
        await _lapse(rt, tid)
        frames = await _turn(client, tid, OWNER, {"message": {"content": QUESTION}})
        assert frames[-1]["event"] == "chat.done", [f["event"] for f in frames]
        after = await _messages(client, tid)
        assert after[-1]["content"] == ANSWER, after[-1]
        assert [m.get("runId") for m in after if m.get("running")] == [], "the dead reply still reads as running"


async def test_a_dead_reply_whose_crash_was_not_recorded_reads_as_stopped_before_the_later_reply(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _platform(database_url) as client:
        tid = await _taken_over_unrecorded(client, monkeypatch)
        after = await _messages(client, tid)
        dead = next(m for m in after if m.get("runId") == DEAD)
        assert (dead.get("running"), dead.get("stopping"), dead.get("stopped")) == (None, None, True), (
            f"the dead reply does not read as stopped: {dead}"
        )
        assert [(m["role"], m["content"]) for m in after[-4:]] == [
            ("user", QUESTION),
            ("assistant", HALF_WRITTEN),
            ("user", LATER),
            ("assistant", ANSWER),
        ], after
        assert not after[-1].get("running") and not after[-1].get("stopped"), after[-1]


async def test_a_dead_reply_nobody_has_taken_over_reads_as_stopped_once_its_lease_lapsed(database_url: str) -> None:
    async with _platform(database_url) as client:
        tid = await _die_half_written(client)
        dead = (await _messages(client, tid))[-1]
        assert (dead.get("runId"), dead["content"]) == (DEAD, HALF_WRITTEN), dead
        assert (dead.get("running"), dead.get("stopping"), dead.get("stopped")) == (None, None, True), (
            f"the dead reply does not read as stopped: {dead}"
        )


async def test_a_stop_on_a_dead_reply_a_later_reply_took_over_from_is_refused(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _platform(database_url) as client:
        tid = await _taken_over_unrecorded(client, monkeypatch)
        refused = await client.post(f"/v1/threads/{tid}/runs/{DEAD}/cancel", headers=OWNER)
        assert refused.status_code == 409, f"a stop nothing will act on was accepted: {refused.text}"
        assert refused.json()["error"]["code"] == "run_finished", refused.text
        store = _runtime(client).graph_store
        assert store is not None
        with tenant_scope("local"):
            meta = await store.meta(tid)
        assert stop_of(meta, DEAD) is None, f"the refused stop is still on the thread: {meta}"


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


EDITED = "What is the daily wire limit for a business account?"


async def test_a_thread_read_in_the_instant_a_message_is_edited_shows_the_edited_conversation(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = HeldModel()
    held.go.set()
    async with _platform(database_url, held.answer) as client:
        tid = await _start(client, OWNER)
        await _turn(client, tid, OWNER, {"message": {"content": QUESTION}})
        asked = (await _messages(client, tid))[0]["id"]
        held.go.clear()
        held.asked.clear()
        edit = {"runId": "run_edited", "message": {"content": EDITED, "edit": asked}}
        page: asyncio.Task[Any] | None = None

        def edited_after(read: Any) -> Any:
            """`read`, and once the first of the thread read's two reads has returned, the question is edited: its
            old turn is superseded and the new reply is at its model call before the other read starts."""

            async def then_edits(*args: Any, **kw: Any) -> Any:
                nonlocal page
                got = await read(*args, **kw)
                if page is None:
                    page = asyncio.create_task(_turn(client, tid, OWNER, edit))
                    await asyncio.wait_for(held.asked.wait(), 60)
                return got

            return then_edits

        try:
            monkeypatch.setattr(EventLog, "for_threads", edited_after(EventLog.for_threads))
            monkeypatch.setattr(GraphStore, "runs", edited_after(GraphStore.runs))
            read = await asyncio.wait_for(_messages(client, tid), 90)
            monkeypatch.undo()
            assert page is not None, "the thread read made neither of its two reads"
            assert [(m["role"], m["content"]) for m in read[:1]] == [("user", EDITED)], (
                f"the edited question is not shown: {read}"
            )
            assert [m.get("runId") for m in read if m.get("running")] == ["run_edited"], read
            # What the next read shows: the instant changed nothing about the conversation.
            assert read == await _messages(client, tid)
        finally:
            held.go.set()
            if page is not None:
                await asyncio.wait([page], timeout=60)


async def test_a_reply_whose_process_died_stops_reading_as_running_once_a_spent_budget_is_answered(
    database_url: str,
) -> None:
    async with _platform(database_url) as client:
        tid, _ = await paused(client)
        rt = _runtime(client)
        store, leases = rt.graph_store, rt.leases
        assert store is not None and leases is not None
        # Continue was pressed: the resume run is running under a live lease, until its process dies and it lapses.
        generation = await leases.acquire(tid, DEAD)
        resume = {"resume": {"decision": "approved"}}
        with tenant_scope("local"):
            assert await store.start_run(DEAD, tid, "resume", now_iso(), resume, generation=generation)
        before = await _messages(client, tid)
        assert [m.get("runId") for m in before if m.get("running")] == [DEAD], before
        await _lapse(rt, tid)
        again = await client.post(f"/chat/threads/{tid}/budget", json={"action": "continue"}, headers=OWNER)
        assert again.status_code == 200, again.text
        after = await _messages(client, tid)
        assert [m.get("runId") for m in after if m.get("running")] == [], "the dead reply still reads as running"


async def test_a_stop_asked_for_after_a_reply_died_stops_the_run_that_recovers_it(database_url: str) -> None:
    async with _platform(database_url) as client:
        tid = await _start(client, OWNER)
        await _turn(client, tid, OWNER, {"message": {"content": QUESTION}})
        rt = _runtime(client)
        await _die_mid_reply(rt, tid)
        stopping = await client.post(f"/v1/threads/{tid}/runs/{DEAD}/cancel", headers=OWNER)
        assert stopping.status_code == 200 and stopping.json()["data"]["status"] == "stopping", stopping.text
        recovery = await as_thread_tenant(rt, tid, lambda: recover(rt, tid, DEAD))
        assert recovery is not None, "the dead reply was not recovered"
        store = rt.graph_store
        assert store is not None
        with tenant_scope("local"):
            meta = await store.meta(tid)
        assert stop_of(meta, recovery) is not None, f"the stop does not name the recovery run {recovery}: {meta}"


async def test_a_reply_stopped_after_its_process_died_ends_stopped(
    database_url: str,
) -> None:
    held = HeldModel()
    held.go.set()
    async with _platform(database_url, held.answer) as client:
        rt = _runtime(client)
        store, leases = rt.graph_store, rt.leases
        assert store is not None and leases is not None
        # What a first message's run is started with, read from a conversation that answered one.
        answered = await _start(client, OWNER)
        await _turn(client, answered, OWNER, {"message": {"content": QUESTION}})
        with tenant_scope("local"):
            asked = (await store.runs(answered))[0].input
        # A conversation whose first reply died before its first checkpoint: the run that recovers it starts the
        # question again, so a recovery nobody stopped asks the model.
        tid = await _start(client, OWNER)
        generation = await leases.acquire(tid, DEAD)
        with tenant_scope("local"):
            assert await store.start_run(DEAD, tid, "input", now_iso(), asked, generation=generation)
        async with rt.db.begin() as c:
            await c.execute(thread_leases.update().where(thread_leases.c.thread_id == tid).values(expires_at=1.0))
        stopping = await client.post(f"/v1/threads/{tid}/runs/{DEAD}/cancel", headers=OWNER)
        assert stopping.status_code == 200, stopping.text
        recovery = await as_thread_tenant(rt, tid, lambda: recover(rt, tid, DEAD))
        assert recovery is not None, "the dead reply was not recovered"
        recovered = [m for m in await _messages(client, tid) if m.get("runId") == recovery]
        assert [m.get("stopped") for m in recovered] == [True], (
            f"the recovered reply does not read as stopped: {recovered}"
        )
        assert not recovered[0]["content"] and not recovered[0].get("running"), recovered


async def test_a_running_reply_a_stop_was_asked_for_reads_as_stopping_until_it_ends(database_url: str) -> None:
    async with _held_reply(database_url) as (client, held, tid, run):
        before = await _messages(client, tid)
        assert [m["id"] for m in before if m.get("stopping")] == [], "a reply nobody stopped reads as stopping"
        asked = await client.post(f"/v1/threads/{tid}/runs/{run}/cancel", headers=OWNER)
        assert asked.status_code == 200 and asked.json()["data"]["status"] == "stopping", asked.text
        during = await _messages(client, tid)
        assert [m.get("runId") for m in during if m.get("running")] == [run], during
        # Only the reply the stop names: a page opened now shows it as stopping and asks for no second stop.
        assert [m.get("runId") for m in during if m.get("stopping") is True] == [run], (
            f"the running reply does not say a stop was asked for: {during[-1]}"
        )
        held.go.set()
        leases = _runtime(client).leases
        assert leases is not None

        async def let_go() -> bool:
            return await leases.held(tid) is None

        await until(let_go, 60)
        after = await _messages(client, tid)
        assert not [m["id"] for m in after if m.get("running") or m.get("stopping")], after
