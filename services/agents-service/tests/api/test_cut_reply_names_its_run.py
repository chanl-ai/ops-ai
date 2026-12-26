"""A reply that waits for the workflow run its call started, through the chat's routes, by failure mode: the service is
killed during the wait, and the stored call and its plan step never name the run, so the chat shows no card and no link
to it; the live stream names the run only once the call ends, or the naming draws the call a second time."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest
from httpx import AsyncClient

from ops_agents.api import child_runs
from ops_agents.api.deps import Runtime
from tests.api.test_chat_workflow_runs import (  # noqa: F401
    CALL,
    TOOL,
    Desk,
    Lines,
    chat,
    desk,  # pyright: ignore[reportUnusedImport]
    messages,
    model,  # pyright: ignore[reportUnusedImport]
    run_named,
    runs,
    say,
    stored_calls,
)
from tests.api.test_workflow_call_next_message import worked

# The call waits far longer than a test takes, so only a worker that ends the run ends the wait.
WAIT_SECONDS = 60.0
# How long a test looks for what the service writes while the call waits.
LOOK_SECONDS = 3.0

Frames = list[dict[str, Any]]


async def until[T](read: Callable[[], Awaitable[T]], good: Callable[[T], bool], seconds: float = LOOK_SECONDS) -> T:
    """What `read` gives once it is `good`, or its last answer when the time is up."""
    clock = asyncio.get_running_loop()
    end = clock.time() + seconds
    while True:
        got = await read()
        if good(got) or clock.time() >= end:
            return got
        await asyncio.sleep(0.05)


@asynccontextmanager
async def waiting_reply(
    c: AsyncClient, rt: Runtime, lines: Lines, thread: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[tuple[asyncio.Task[Frames], str]]:
    """A reply whose workflow call waits for a run no worker has taken: the reply under way, and the run's id."""
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", WAIT_SECONDS)
    lines.then(CALL, "The report is made.")
    sending = asyncio.create_task(say(c, thread, "Make the report, then send it."))
    try:
        found = await until(lambda: runs(rt), lambda rows: bool(rows) or sending.done(), 10)
        assert [status for _, status in found] == ["queued"] and not sending.done(), f"no call waits for a run: {found}"
        yield sending, found[0][0]
    finally:
        if not sending.done():
            # The run's end ends the call's wait, and with it the reply.
            await worked(rt)
            await asyncio.wait_for(sending, 10)


async def test_a_reply_killed_while_its_call_waits_is_stored_with_the_run_it_started(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, rt = desk
    thread = await chat(c)

    async def reply() -> dict[str, Any]:
        found = [m for m in await messages(c, thread) if m["role"] == "assistant"]
        return found[-1] if found else {}

    def step_runs(message: dict[str, Any]) -> object:
        parts = cast(Frames, message.get("parts") or [])
        plans = [p for p in parts if p["id"] == "wp_plan"]
        return plans[-1]["data"][0].get("runIds") if plans else "no plan is drawn"

    def names_it(message: dict[str, Any]) -> bool:
        return any(run_named(x) for x in stored_calls(message)) and bool(step_runs(message))

    async with waiting_reply(c, rt, model, thread, monkeypatch) as (sending, run):
        # Read during the wait: a killed process writes nothing more, so this is the chat it leaves behind.
        left = await until(reply, names_it)
        assert not sending.done() and await runs(rt) == [(run, "queued")], "the call no longer waits for its run"
        made = [x for x in stored_calls(left) if x["name"] == TOOL]
        assert [x["status"] for x in made] == ["running"], f"the call is not stored once, as running: {made}"
        assert (run_named(made[0]), step_runs(left)) == (run, [run]), (
            f"the stored call and its plan step do not both name run {run}: "
            f"call output {made[0].get('output')}, step runIds {step_runs(left)}"
        )


async def test_the_stream_names_the_run_while_its_call_waits_and_shows_the_call_once(
    desk: Desk,  # noqa: F811
    model: Lines,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, rt = desk
    thread = await chat(c)
    async with waiting_reply(c, rt, model, thread, monkeypatch) as (sending, run):
        await worked(rt)
        events = await asyncio.wait_for(sending, 10)

    sent = [e for e in events if e["type"] in ("tool_start", "tool_end") and e["call"]["name"] == TOOL]
    [call_id] = {e["call"]["id"] for e in sent}
    assert [e["type"] for e in sent].count("tool_end") == 1 and sent[-1]["type"] == "tool_end", sent
    assert run_named(sent[-1]["call"]) == run, f"the call's end does not name its run: {sent[-1]}"

    # The chat a person reads, and the run's trace, each hold the one call, ended.
    [reply] = [m for m in await messages(c, thread) if m["role"] == "assistant"]
    kept = [(x["id"], x["status"]) for x in stored_calls(reply) if x["name"] == TOOL]
    assert kept == [(call_id, "success")], f"the finished message does not show the call once: {kept}"
    [turn] = (await c.get(f"/v1/threads/{thread}/runs")).json()["data"]
    trace = await c.get(f"/v1/threads/{thread}/runs/{turn['runId']}/trace", params={"kind": "tool"})
    assert trace.status_code == 200, trace.text
    steps = [(s["callId"], s["status"]) for s in trace.json()["data"]["steps"] if s["tool"] == TOOL]
    assert steps == [(call_id, "ok")], f"the run trace does not show the call once: {steps}"

    named = [(e["call"]["status"], run_named(e["call"])) for e in sent[:-1] if run_named(e["call"])]
    assert named == [("running", run)], f"the stream does not name run {run} once before the call's end: {sent[:-1]}"
