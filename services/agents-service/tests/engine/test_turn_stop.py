"""A chat turn stopped while it runs (POST /v1/threads/{id}/runs/{run}/cancel), by failure mode: the stop is asked of
a process that does not run the turn, and the turn still calls the tool the model asked for, or the model again; the
reply is not shown as stopped; and the stop of one run stops the thread's next.

Two app instances on one database stand in for two processes, as test_chat_turns.py does. The model is held on its
first call until the stop is asked, so the stop lands while the turn runs."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver

from ops_agent_kernel.testing import Answer
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from tests import conftest
from tests.api.test_chat import new_thread
from tests.conftest import SEED, FakeGraphModels, empty_engine, sse_events, started


class Held:
    """The scripted model, held on the turn's first call until `release` is set; counts the turn's calls."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.inner = conftest.scripted

    async def __call__(self, messages: list[Json], tools: list[Json]) -> Answer:
        if conftest.last_user_text(messages).startswith("<remember>"):
            return self.inner(messages, tools)  # what the chat learns is a model call of its own, after the reply
        self.calls += 1
        if self.calls == 1:
            self.asked.set()
            await self.release.wait()
        return self.inner(messages, tools)


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Held:
    h = Held()
    monkeypatch.setattr(conftest, "scripted", h)
    return h


@pytest.fixture
async def procs(database_url: str, held: Held) -> AsyncIterator[tuple[tuple[FastAPI, AsyncClient], AsyncClient]]:
    saver = InMemorySaver()
    settings = Settings(database_url=database_url, seed_dir=SEED, sweep_interval_seconds=3600)
    async with contextlib.AsyncExitStack() as stack:
        engine = await stack.enter_async_context(empty_engine(database_url))
        a = await stack.enter_async_context(started(engine, settings, FakeGraphModels(), checkpointer=saver))
        _, b = await stack.enter_async_context(started(engine, settings, FakeGraphModels(), checkpointer=saver))
        yield a, b


async def running_run(client: AsyncClient, thread_id: str) -> str:
    res = await client.get(f"/v1/threads/{thread_id}/runs")
    assert res.status_code == 200, res.text
    running = [r["runId"] for r in res.json()["data"] if r["status"] == "running"]
    assert len(running) == 1, res.text
    return str(running[0])


async def test_a_turn_stopped_from_another_process_runs_no_tool_and_no_further_model_call(
    procs: tuple[tuple[FastAPI, AsyncClient], AsyncClient], held: Held
) -> None:
    (_, a), b = procs
    tid = (await new_thread(a))["id"]
    # The scripted model answers CHQ- with a lookup_account call: the call the stop must keep from running.
    sending = asyncio.create_task(
        a.post(
            f"/chat/threads/{tid}/messages",
            json={"content": "What is on account CHQ-2219?"},
            headers={"Accept": "text/event-stream"},
        )
    )
    await asyncio.wait_for(held.asked.wait(), 30)
    run_id = await running_run(b, tid)
    stop = await b.post(f"/v1/threads/{tid}/runs/{run_id}/cancel")
    assert stop.status_code == 200, stop.text
    assert stop.json()["data"] == {"threadId": tid, "runId": run_id, "status": "stopping"}
    held.release.set()
    res = await asyncio.wait_for(sending, 60)
    assert res.status_code == 200, res.text
    frames: list[dict[str, Any]] = sse_events(res.text)

    start = next(f for f in frames if f.get("type") == "start")
    assert start["runId"] == run_id, start
    ran = [f for f in frames if f.get("type") in ("tool_end", "tool_result") and "lookup_account" in str(f)]
    assert not ran, f"the stopped turn still ran the tool: {ran}"
    assert held.calls == 1, f"the stopped turn called the model {held.calls} times"

    # The reply is shown stopped, and the run ended: a second stop is refused.
    read = await b.get(f"/chat/threads/{tid}")
    assert read.status_code == 200, read.text
    replies = [m for m in read.json()["data"]["messages"] if m["role"] == "assistant"]
    assert replies and replies[-1].get("stopped") is True, replies[-1:]
    again = await b.post(f"/v1/threads/{tid}/runs/{run_id}/cancel")
    assert again.status_code == 409 and again.json()["error"]["code"] == "run_finished", again.text


async def test_the_stop_of_one_run_leaves_the_threads_next_run_alone(
    procs: tuple[tuple[FastAPI, AsyncClient], AsyncClient], held: Held
) -> None:
    (_, a), b = procs
    tid = (await new_thread(a))["id"]
    sending = asyncio.create_task(
        a.post(f"/chat/threads/{tid}/messages", json={"content": "Hello"}, headers={"Accept": "text/event-stream"})
    )
    await asyncio.wait_for(held.asked.wait(), 30)
    stop = await b.post(f"/v1/threads/{tid}/runs/{await running_run(b, tid)}/cancel")
    assert stop.status_code == 200, stop.text
    held.release.set()
    await asyncio.wait_for(sending, 60)

    nxt = await a.post(
        f"/chat/threads/{tid}/messages", json={"content": "Hello again"}, headers={"Accept": "text/event-stream"}
    )
    assert nxt.status_code == 200, nxt.text
    text = "".join(str(f.get("delta") or f.get("text") or "") for f in sse_events(nxt.text))
    assert text, f"the next run said nothing: {nxt.text[:400]}"
    read = await a.get(f"/chat/threads/{tid}")
    last = [m for m in read.json()["data"]["messages"] if m["role"] == "assistant"][-1]
    assert not last.get("stopped"), last
