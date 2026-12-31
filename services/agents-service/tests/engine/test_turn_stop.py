"""A chat turn stopped while it runs (POST /v1/threads/{id}/runs/{run}/cancel), by failure mode: the stop is asked of
a process that does not run the turn, and the turn still calls the tool the model asked for, or the model again; the
reply is not shown as stopped; the stop of one run stops the thread's next; and an agent step of a workflow the reply
started goes on after the stop.

Two app instances on one database stand in for two processes, as test_chat_turns.py does. The model is held on its
first call until the stop is asked, so the stop lands while the turn runs."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver

from ops_agent_kernel.testing import Answer
from ops_agents.api.deps import Runtime
from ops_agents.api.workflow_registry import move_pointer
from ops_agents.graphs.definition import WorkflowDefinition
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_service_kit.http import Json
from ops_service_kit.ids import now_iso
from ops_service_kit.settings import Settings
from tests import conftest
from tests.api.test_chat import new_thread
from tests.conftest import SEED, FakeGraphModels, empty_engine, sse_events, started


class Held:
    """The scripted model, held on one call until `release` is set: the turn's first, or the first whose user text
    starts with `held_at`. Counts the calls, and in `matched` those whose user text starts so."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.held_at = ""
        self.matched = 0
        self.inner = conftest.scripted

    async def __call__(self, messages: list[Json], tools: list[Json]) -> Answer:
        if conftest.last_user_text(messages).startswith("<remember>"):
            return self.inner(messages, tools)  # what the chat learns is a model call of its own, after the reply
        self.calls += 1
        matches = conftest.last_user_text(messages).startswith(self.held_at)
        self.matched += matches
        if matches and not self.asked.is_set():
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


async def test_a_stop_reaches_the_agent_step_of_a_workflow_the_reply_started(
    procs: tuple[tuple[FastAPI, AsyncClient], AsyncClient], held: Held
) -> None:
    (app, a), b = procs
    rt = cast(Runtime, app.state.runtime)
    assert rt.graph_store is not None
    seeded: list[Json] = json.loads((SEED / "chat_agents.json").read_text())
    step_agent = next(x for x in seeded if x["id"] == "ag_fraud")
    d = WorkflowDefinition.model_validate(
        {
            "name": "dispute_email",
            "version": 0,
            "entry": "look",
            "nodes": [
                {"id": "look", "kind": "agent_turn", "config": {"agent": step_agent}},
                {"id": "done", "kind": "end", "config": {"status": "handled"}},
            ],
            "edges": [{"source": "look", "target": "done"}],
        }
    )
    with tenant_scope(LOCAL_TENANT):
        version = await rt.graph_store.publish(d.name, d.model_dump(mode="json"), d.digest(), now_iso())
        await move_pointer(rt, d.name, version, by="test")
    at = next(i for i, x in enumerate(rt.catalog.agents) if x.id == "ag_dispute")
    agent = rt.catalog.agents[at]
    rt.catalog.agents[at] = agent.model_copy(update={"tools": [*agent.tools, "workflow:dispute_email"]})
    # The reply's own calls come first; the one held is the agent step's, told the case's email, which asks for a
    # lookup.
    held.held_at = "From: "
    made = await a.post("/chat/threads", json={"agentId": "ag_dispute", "kbIds": []})
    assert made.status_code == 201, made.text
    tid = made.json()["data"]["id"]
    sending = asyncio.create_task(
        a.post(
            f"/chat/threads/{tid}/messages",
            json={"content": "Start workflow dispute_email: What is on account CHQ-2219?"},
            headers={"Accept": "text/event-stream"},
        )
    )
    await asyncio.wait_for(held.asked.wait(), 30)
    with tenant_scope(LOCAL_TENANT):
        cases = [t for t in await rt.graph_store.thread_rows("dispute_email") if t.parent_thread_id == tid]
    assert len(cases) == 1, "the call held is the agent step's, inside a case the reply started"
    stop = await b.post(f"/v1/threads/{tid}/runs/{await running_run(b, tid)}/cancel")
    assert stop.status_code == 200, stop.text
    held.release.set()
    res = await asyncio.wait_for(sending, 60)
    assert res.status_code == 200, res.text
    # A lookup the step ran would be followed by its next model call, so one call in all says neither was made.
    # The reply's own next call is not counted: a Stop that lands while a tool runs does not keep it from starting.
    assert held.matched == 1, f"the stopped reply's step asked the model {held.matched} times"
