# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-agents-4 a person retries a chat reply that failed on a busy model, api layer:
docs/usecases/agents-service/a-person-retries-a-chat-reply.md.

The agents service on the target, its model the fake provider, whose rules answer a "retry check" question with a
tool search and then refuse the next call once as busy. A builder asks, retries the failed reply and reads the
conversation again. The conversation the run makes is deleted."""

from __future__ import annotations

from typing import Any

import httpx
from usecase_harness import check, client, data, finish, scratch

STREAM = {"Accept": "text/event-stream"}


def shown(api: httpx.Client, thread: str) -> list[dict[str, Any]]:
    """The conversation as a reload reads it."""
    return data(api.get(f"/chat/threads/{thread}"))["messages"]


with scratch() as run, client("agents", "builder", run) as api:
    # The run's name makes the question new, so the fake provider is busy once for this conversation too.
    question = f"retry check {run.name('ask')}: which tool reads a wire limit?"
    listed = api.get("/chat/agents")
    assert listed.status_code == 200 and data(listed), listed.text[:300]
    agent = data(listed)[0]["id"]
    opened = api.post("/chat/threads", json={"agentId": agent, "kbIds": []})
    assert opened.status_code == 201, opened.text[:300]
    thread = data(opened)["id"]

    # The model answers with a tool search, then is too busy to write the reply.
    sent = api.post(f"/chat/threads/{thread}/messages", json={"content": question}, headers=STREAM, timeout=120)
    failed = shown(api, thread)[-1] if sent.status_code == 200 else {}
    check(
        "1 the reply stops part-way on a busy model and can be retried",
        failed.get("role") == "assistant" and bool(failed.get("errorCode")) and failed.get("canRetry") is True,
        {"status": sent.status_code, "errorCode": failed.get("errorCode"), "canRetry": failed.get("canRetry")},
    )

    # The person presses Retry on the failed reply.
    url = f"/v1/threads/{thread}/messages/{failed.get('id')}/retry"
    retried = api.post(url, json={}, headers=STREAM, timeout=120)
    check("2 Retry runs the failed reply again (200)", retried.status_code == 200, retried.text[:200])

    # Non-vacuous with step 1: the conversation that showed a failed reply now shows one question and one finished
    # reply, so a retry that asked again or kept the failed reply fails here.
    after = shown(api, thread)
    check(
        "3 the reply finishes and the question shows once",
        [(m["role"], m.get("errorCode")) for m in after] == [("user", None), ("assistant", None)]
        and after[0]["content"] == question
        and "second try" in after[-1]["content"]
        and after[-1]["id"] != failed.get("id"),
        [(m["role"], m.get("errorCode"), str(m.get("content"))[:60]) for m in after],
    )

finish()
