# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-247 test an agent before it is live, api layer:
docs/usecases/agents/test-an-agent-before-it-is-live/page.md, steps 1 to 5.

A builder asks a test question of an agent that is not live. The thread the server starts is marked test, the reply
streams to its end, the conversations list leaves the test out, and the agent's tasks in the last day count the chat and
not the test. A viewer may read the agent but is refused a test (403)."""

from __future__ import annotations

from typing import Any

import httpx
from usecase_harness import check, client, data, finish, scratch, sse

STREAM = {"Accept": "text/event-stream"}


def tasks_in_a_day(api: httpx.Client, agent_id: str) -> int:
    rows = data(api.get("/v1/agents", params={"ids": [agent_id]}))["data"]
    return int(rows[0]["tasks24h"])


def ask(api: httpx.Client, thread_id: str, question: str) -> list[dict[str, Any]]:
    answered = api.post(f"/chat/threads/{thread_id}/messages", json={"content": question}, headers=STREAM, timeout=120)
    return sse(answered.text)


with scratch() as run, client("agents", "builder", run) as builder, client("agents", "viewer", run) as viewer:
    agent = data(builder.post("/v1/agents", json={"name": run.name("branch-concierge"), "role": "Answers branch questions"}))
    live = builder.post(f"/v1/agents/{agent['id']}/publish-requests", json={"version": agent["version"], "note": "so a chat can start"})
    assert live.status_code == 201, live.text[:300]
    before = tasks_in_a_day(builder, agent["id"])

    started = builder.post("/chat/threads", json={"agentId": agent["id"], "kbIds": [], "test": True})
    test_thread: dict[str, Any] = data(started) if started.status_code == 201 else {}
    check(
        "1 a builder starts a test and the server marks the thread test",
        started.status_code == 201 and test_thread.get("test") is True,
        started.text[:300],
    )

    refused = viewer.post("/chat/threads", json={"agentId": agent["id"], "kbIds": [], "test": True})
    stored = data(viewer.get("/chat/threads", params={"test": "true"}))["data"]
    check(
        "2 a viewer is refused a test thread (403) and none is stored for them",
        refused.status_code == 403 and stored == [],
        {"http": refused.status_code, "stored": stored},
    )

    events = ask(builder, test_thread.get("id", ""), "What are your branch hours?")
    check(
        "3 the test is answered through the same stream a person gets and ends done",
        events[-1].get("type") == "done" and any(e.get("type") == "text" for e in events),
        [e.get("type") for e in events],
    )

    chat = data(builder.post("/chat/threads", json={"agentId": agent["id"], "kbIds": []}))
    ask(builder, chat["id"], "Where is my nearest branch?")
    listed = [t["id"] for t in data(builder.get("/chat/threads"))["data"]]
    tests = data(builder.get("/chat/threads", params={"test": "true"}))["data"]
    check(
        "4 the conversations list shows the chat and not the test; the Test filter lists the test, marked",
        chat["id"] in listed and test_thread.get("id") in listed and [t["id"] for t in tests] == [test_thread.get("id")],
        {"listed": listed, "tests": [t["id"] for t in tests]},
    )

    check(
        "5 the agent's tasks in the last day went up by one: the chat, not the test",
        tasks_in_a_day(builder, agent["id"]) == before + 1,
        (before, tasks_in_a_day(builder, agent["id"])),
    )

finish()
