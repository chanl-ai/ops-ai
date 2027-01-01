"""A conversation's turn on the documented thread stream, by failure mode: a frame that is not the chat frame its
event names, or a last frame that differs from the thread read; a reconnect that loses or repeats a frame, the held
approval card included, or a reply after an approval that no reconnect can read; a repeated run id that starts a new
turn; a card shown unmasked to a reader who may not decide it; a spent budget answered here without the chat's own
rules, or not answered at all for an admin who cannot read the conversation; and, for a page reloaded during a
reply, a thread read that does not say which reply is running or goes on saying so, a second reader who misses or
repeats what was written before it came, and a running reply read or stopped by someone who may not read the chat."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from httpx import AsyncClient
from pydantic import TypeAdapter

from ops_agents.api.deps import Runtime
from ops_contracts.thread_events import ChatFrame
from tests.api.test_chat_budget import (
    ADMIN,
    OTHER,
    OWNER,
    dev_platform,  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
    paused,
)
from tests.api.test_chat_on_graph import stack  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
from tests.api.test_chat_route_pins import ANSWER, HeldModel
from tests.api.test_write_approval_policy import person
from tests.conftest import sse_events, step_up
from tests.model_gateway import platform_through_gateway

QUESTION = "What is the daily wire limit for a personal account?"
WIRE = "Place a 24-hour hold on wire W-88213"
STREAM = {"Accept": "text/event-stream"}
_FRAMES = TypeAdapter(list[ChatFrame])


def _drawn(frames: list[dict[str, Any]]) -> str:
    """The frames without each card's `asOf`: when this copy was drawn, the one value two reads differ in."""
    return re.sub(r'"asOf": "[^"]*"', "", json.dumps(frames, sort_keys=True))


async def _start(client: AsyncClient, who: dict[str, str]) -> str:
    made = await client.post("/v1/threads", json={"chat": {"agentId": "ag_fraud", "kbIds": ["kb_people"]}}, headers=who)
    assert made.status_code == 201, made.text
    return str(made.json()["data"]["id"])


async def _turn(client: AsyncClient, tid: str, who: dict[str, str], body: dict[str, Any]) -> list[dict[str, Any]]:
    res = await client.post(f"/v1/threads/{tid}/runs/stream", json=body, headers={**who, **STREAM})
    assert res.status_code == 200, res.text
    return sse_events(res.text)


async def _reattach(client: AsyncClient, tid: str, run: str, who: dict[str, str], after: int) -> list[dict[str, Any]]:
    res = await client.get(
        f"/v1/threads/{tid}/runs/{run}/events", params={"after": after, "follow": "false"}, headers={**who, **STREAM}
    )
    assert res.status_code == 200, res.text
    return sse_events(res.text)


async def test_every_frame_is_the_chat_frame_it_names_and_done_is_the_thread_read(dev_platform: AsyncClient) -> None:  # noqa: F811
    tid = await _start(dev_platform, OWNER)
    sent = await _turn(dev_platform, tid, OWNER, {"message": {"content": "Look up CHQ-2219"}})
    frames = _FRAMES.validate_python(sent)
    kinds = [f.event for f in frames]
    assert kinds[0] == "chat.start" and kinds[-1] == "chat.done", kinds
    assert {"chat.tool_start", "chat.tool_end", "chat.text"} <= set(kinds), kinds
    assert [f.seq for f in frames] == sorted({f.seq for f in frames}), "seq is the log row, rising and unique"
    cited = _FRAMES.validate_python(await _turn(dev_platform, tid, OWNER, {"message": {"content": QUESTION}}))
    assert "chat.citations" in [f.event for f in cited]
    read = (await dev_platform.get(f"/v1/threads/{tid}", headers=OWNER)).json()["data"]
    assert cited[-1].model_dump(mode="json", by_alias=True)["data"]["message"] == read["messages"][-1]


async def test_a_conversation_takes_a_message_and_any_other_thread_none(dev_platform: AsyncClient) -> None:  # noqa: F811
    tid = await _start(dev_platform, OWNER)
    res = await dev_platform.post(f"/v1/threads/{tid}/runs/stream", json={"input": {"q": 1}}, headers=OWNER)
    assert res.status_code == 409 and res.json()["error"]["code"] == "chat_needs_message", res.text
    both = await dev_platform.post(
        f"/v1/threads/{tid}/runs/stream", json={"input": {}, "message": {"content": "hi"}}, headers=OWNER
    )
    assert both.status_code == 400 and both.json()["error"]["code"] == "validation_failed", both.text


async def test_a_reconnect_sends_each_later_frame_once_and_the_resumed_reply(
    stack: tuple[AsyncClient, Runtime],  # noqa: F811
) -> None:
    """On SQLite, where a turn's frames are logged when its run ends; the other tests run on PostgreSQL."""
    client, _ = stack
    me: dict[str, str] = {}
    tid = await _start(client, me)
    live = await _turn(client, tid, me, {"runId": "run_wire_hold", "message": {"content": WIRE}})
    run = live[0]["runId"]
    assert run == "run_wire_hold"
    events = [f["event"] for f in live]
    assert events[-2:] == ["chat.widget", "chat.done"] and live[-2]["data"]["widget"]["kind"] == "approval", events
    # The stream dropped after its third frame: the reconnect sends the rest once each, the held card included.
    assert _drawn(await _reattach(client, tid, run, me, live[2]["seq"])) == _drawn(live[3:])
    # The same run id again replays the turn's frames; it starts no second turn.
    assert _drawn(await _turn(client, tid, me, {"runId": run, "message": {"content": WIRE}})) == _drawn(live)
    runs = (await client.get(f"/v1/threads/{tid}/runs")).json()["data"]
    assert [r["kind"] for r in runs] == ["input"], runs
    # The run's steps are still in its trace: chat frames are logged beside its events, not instead of them.
    trace = (await client.get(f"/v1/threads/{tid}/runs/{run}/trace")).json()["data"]
    assert trace["steps"], trace
    card = live[-2]["data"]["widget"]
    url = f"/chat/threads/{tid}/messages/{live[0]['data']['messageId']}/widgets/{card['id']}/actions"
    approved = await client.post(url, json={"type": "approve", "stepUpToken": await step_up(client)})
    assert approved.status_code == 200, approved.text
    runs = (await client.get(f"/v1/threads/{tid}/runs")).json()["data"]
    resumed = next(r["runId"] for r in runs if r["kind"] == "resume")
    after = _FRAMES.validate_python(await _reattach(client, tid, resumed, me, 0))
    assert [f.event for f in after].count("chat.done") == 1 and after[-1].event == "chat.done", after


async def test_a_reader_who_may_not_decide_sees_the_card_masked(dev_platform: AsyncClient) -> None:  # noqa: F811
    tid = await _start(dev_platform, OTHER)
    live = await _turn(dev_platform, tid, OTHER, {"message": {"content": WIRE}})
    card = next(f["data"]["widget"] for f in live if f["event"] == "chat.widget")
    # The log holds the card as the turn wrote it; whether this reader may decide it is applied as it is sent.
    assert card["canDecide"] is False, card
    replay = await _reattach(dev_platform, tid, live[0]["runId"], OTHER, 0)
    assert _drawn(replay) == _drawn(live)


async def test_a_spent_budget_is_answered_on_the_stream_by_the_chats_rules(dev_platform: AsyncClient) -> None:  # noqa: F811
    tid, _ = await paused(dev_platform)
    continued = await _turn(dev_platform, tid, OWNER, {"resume": {"decision": "approved"}})
    assert continued[0]["event"] == "chat.start" and continued[-1]["event"] == "chat.done", continued
    _FRAMES.validate_python(continued)
    tid, _ = await paused(dev_platform)
    raise_ = {"resume": {"decision": "approved", "budget": {"maxCalls": 10}}}
    refused = await dev_platform.post(f"/v1/threads/{tid}/runs/stream", json=raise_, headers=OTHER)
    assert refused.status_code == 403, refused.text
    # An admin who did not start the conversation, and may not read it, raises its cap and reads the reply.
    raised = await _turn(dev_platform, tid, ADMIN, raise_)
    assert raised[0]["event"] == "chat.start" and raised[-1]["event"] == "chat.done", [f["event"] for f in raised]
    _FRAMES.validate_python(raised)


@asynccontextmanager
async def _held_reply(database_url: str) -> AsyncGenerator[tuple[AsyncClient, HeldModel, str, str]]:
    """OWNER's conversation with one finished reply and a second one held at its model call, whose reader has gone, as
    a page reloaded during it leaves it: the client, the model to release, the thread and the running reply's run. On
    PostgreSQL, where a frame is logged as it is written."""
    held = HeldModel()
    held.go.set()
    async with platform_through_gateway(database_url, held.answer) as client:
        tid = await _start(client, OWNER)
        await _turn(client, tid, OWNER, {"message": {"content": QUESTION}})
        held.go.clear()
        held.asked.clear()
        page = asyncio.create_task(_turn(client, tid, OWNER, {"runId": "run_reload", "message": {"content": QUESTION}}))
        try:
            await asyncio.wait_for(held.asked.wait(), 30)
            page.cancel()
            await asyncio.wait([page])
            yield client, held, tid, "run_reload"
        finally:
            held.go.set()


async def _messages(client: AsyncClient, tid: str) -> list[dict[str, Any]]:
    res = await client.get(f"/v1/threads/{tid}", headers=OWNER)
    assert res.status_code == 200, res.text
    messages: list[dict[str, Any]] = res.json()["data"]["messages"]
    return messages


async def _follow(client: AsyncClient, tid: str, run: str, after: int = 0) -> list[dict[str, Any]]:
    """The run's frames above seq `after`, by default all, until it ends, as a reloaded page asks for them."""
    res = await client.get(
        f"/v1/threads/{tid}/runs/{run}/events", params={"after": after, "follow": "true"}, headers={**OWNER, **STREAM}
    )
    assert res.status_code == 200, res.text
    return sse_events(res.text)


async def test_the_thread_read_says_which_reply_is_running_until_it_ends(database_url: str) -> None:
    async with _held_reply(database_url) as (client, held, tid, run):
        during = await _messages(client, tid)
        assert [m["role"] for m in during] == ["user", "assistant", "user", "assistant"], during
        # Only the reply being written: neither the finished one before it nor the questions.
        assert [m.get("running") is True for m in during] == [False, False, False, True], during
        assert during[-1]["runId"] == run, during[-1]
        held.go.set()
        frames = await asyncio.wait_for(_follow(client, tid, run), 60)
        assert not frames[-1]["data"]["message"].get("running"), "the last frame is a finished reply"
        after = await _messages(client, tid)
        assert not [m["id"] for m in after if m.get("running")], after


async def test_a_second_reader_gets_the_whole_reply_once_after_the_first_left(database_url: str) -> None:
    async with _held_reply(database_url) as (client, held, tid, run):
        # What was stored before the reader came, which it must not miss.
        stored = await _reattach(client, tid, run, OWNER, 0)
        assert [f["event"] for f in stored][:1] == ["chat.start"], stored
        following = asyncio.create_task(_follow(client, tid, run))
        held.go.set()
        frames = await asyncio.wait_for(following, 60)
        _FRAMES.validate_python(frames)
        kinds = [f["event"] for f in frames]
        assert kinds[0] == "chat.start" and kinds[-1] == "chat.done", kinds
        seqs = [f["seq"] for f in frames]
        assert seqs == sorted(set(seqs)), f"each frame once, in order: {seqs}"
        assert _drawn(frames) == _drawn(await _reattach(client, tid, run, OWNER, 0)), "every frame the reply stored"
        assert "".join(f["data"]["delta"] for f in frames if f["event"] == "chat.text") == ANSWER
        assert frames[-1]["data"]["message"] == (await _messages(client, tid))[-1]


async def test_nobody_else_reads_or_stops_a_running_reply(database_url: str) -> None:
    async with _held_reply(database_url) as (client, held, tid, run):
        elsewhere = person("usr_elsewhere", ["team_fraud"], role="admin")
        own = await _start(client, OTHER)
        for who in (OTHER, ADMIN, elsewhere):
            # The reply's own conversation, and one of the teammate's own that the run is not in.
            for thread in (tid, own):
                read = await client.get(
                    f"/v1/threads/{thread}/runs/{run}/events", params={"follow": "false"}, headers={**who, **STREAM}
                )
                assert read.status_code == 404, (thread == own, read.status_code, read.text)
            stop = await client.post(f"/v1/threads/{tid}/runs/{run}/cancel", headers=who)
            assert stop.status_code == 404, stop.text
        # A teammate's thread read names no reply, running or not; another team's is not found.
        for who in (OTHER, ADMIN):
            sealed = await client.get(f"/v1/threads/{tid}", headers=who)
            assert sealed.status_code == 200 and sealed.json()["data"] == {"id": tid, "readable": False}, sealed.text
        assert (await client.get(f"/v1/threads/{tid}", headers=elsewhere)).status_code == 404
        # The owner reads it, and no refused stop reached it: it ends as written.
        held.go.set()
        frames = await asyncio.wait_for(_follow(client, tid, run), 60)
        assert frames[-1]["event"] == "chat.done" and frames[-1]["data"]["message"]["content"] == ANSWER, frames[-1]
