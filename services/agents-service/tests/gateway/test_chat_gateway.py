"""Chat with the tool gateway on: a money action asked for in chat runs only on the review service's real approval
token, minted once two different people have approved it in the chat widget, also when both approve at the same
moment."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from ops_agents.store.reviews import ReviewStore
from ops_service_kit.errors import ServiceUnavailable
from tests.api.test_approval_names import _twice  # pyright: ignore[reportPrivateUsage]
from tests.api.test_chat import new_thread, send
from tests.conftest import step_up
from tests.gateway.conftest import Gateway
from tests.gateway.test_dispute_e2e import apps  # noqa: F401  # pyright: ignore[reportUnusedImport] - a fixture

LEE = "lee@harborpine.example"
HOLD = "Place a 24-hour hold on wire W-88213"


async def test_a_chat_two_approver_action_runs_on_two_approvals_through_the_gateway(
    apps: tuple[httpx.AsyncClient, FastAPI],  # noqa: F811
    gateway: Gateway,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, app = apps
    thread = await new_thread(runtime)
    _, events = await send(runtime, thread["id"], {"content": "Place a 24-hour hold on wire W-88213"})
    widget = next(e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval")
    url = f"/chat/threads/{thread['id']}/messages/{events[0]['messageId']}/widgets/{widget['id']}/actions"

    first = await runtime.post(url, json={"type": "approve"})
    assert first.status_code == 200, first.text
    assert first.json()["data"]["state"] == "awaiting_second"
    # The same person is not the second one, from the chat or from the task.
    task = f"/reviews/{thread['id']}/decision"
    for again in (
        await runtime.post(url, json={"type": "approve"}),
        await runtime.post(task, json={"decision": "approved"}),
    ):
        assert again.status_code == 403 and "different person" in again.json()["error"]["message"], again.text
    assert await gateway.log.for_thread(thread["id"], tenant_id="local") == []  # nothing ran on one approval

    async def away(*_: Any) -> str:
        raise ServiceUnavailable("The tool gateway did not answer.")

    async def waits_on() -> str:
        messages = (await runtime.get(f"/chat/threads/{thread['id']}")).json()["data"]["messages"]
        return next(w["waitingOn"] for w in messages[-1]["widgets"] if w["id"] == widget["id"])

    assert await waits_on() == "a second approver"
    with monkeypatch.context() as gone:
        gone.setattr(app.state.runtime.approvals, "approval", away)
        lee = {"type": "approve"}
        assert (await runtime.post(url, json=lee, headers={"X-Dev-User": LEE})).status_code == 503
    # Both have approved, so the card asks for no second person.
    assert await waits_on() == widget["waitingOn"]

    second = await runtime.post(url, json={"type": "approve"}, headers={"X-Dev-User": LEE})
    assert second.status_code == 200, second.text
    assert second.json()["data"]["state"] == "approved"
    rows = await gateway.log.for_thread(thread["id"], tenant_id="local")
    assert [(r.tool, r.decision, r.outcome) for r in rows] == [("place_wire_hold", "allow", "ok")]
    reply = (await runtime.get(f"/chat/threads/{thread['id']}")).json()["data"]["messages"][-1]
    assert "hold is in place" in reply["content"]


@pytest.mark.parametrize("route", ["decision", "bulk", "rejected"])
async def test_two_people_approving_at_the_same_moment_both_count(
    apps: tuple[httpx.AsyncClient, FastAPI],  # noqa: F811
    gateway: Gateway,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    """The first approval is held once it is recorded; the second completes the step, and the turn stops again before
    the first is answered."""
    runtime = apps[0]
    if route != "rejected":
        _twice(monkeypatch, "place_wire_hold", "reason")
    thread = str((await new_thread(runtime))["id"])
    await send(runtime, thread, {"content": HOLD})
    name = str((await runtime.get(f"/reviews/{thread}")).json()["data"]["approvalId"])
    tokens = [await step_up(runtime), await step_up(runtime, LEE)]
    held, go = asyncio.Event(), asyncio.Event()
    approve = ReviewStore.approve
    counted: list[list[str] | None] = []

    async def recording(self: Any, *args: Any, **kwargs: Any) -> list[str] | None:
        found = await approve(self, *args, **kwargs)
        counted.append(found)
        if len(counted) == 1:
            held.set()
            await go.wait()
        return found

    monkeypatch.setattr(ReviewStore, "approve", recording)

    async def give(token: str, headers: dict[str, str]) -> Any:
        sent = {"decision": "approved", "stepUpToken": token}
        if route == "bulk":
            body = {**sent, "ids": [thread], "approvalIds": {thread: name}}
            return await runtime.post("/reviews/bulk-decision", json=body, headers=headers)
        return await runtime.post(f"/reviews/{thread}/decision", json={**sent, "approvalId": name}, headers=headers)

    first = asyncio.create_task(give(tokens[0], {}))
    await asyncio.wait_for(held.wait(), 30)
    if route == "rejected":
        no = {"decision": "rejected", "reason": "not this payee", "approvalId": name}
        other = await runtime.post(f"/reviews/{thread}/decision", json=no, headers={"X-Dev-User": LEE})
        assert other.status_code == 200, other.text
        go.set()
        early = await asyncio.wait_for(first, 30)
        assert (early.status_code, early.json()["error"]["code"]) == (409, "already_decided"), early.text
        return
    second = await asyncio.wait_for(give(tokens[1], {"X-Dev-User": LEE}), 30)
    go.set()
    early = await asyncio.wait_for(first, 30)

    assert [len(f or []) for f in counted][:2] == [1, 2], counted
    for answer in (early, second):
        assert answer.status_code == 200, answer.text
        if route == "bulk":
            assert answer.json()["data"] == {"updated": [thread], "skipped": []}, answer.text
    if route == "decision":
        answered = early.json()["data"]
        assert (answered["approvalId"], answered["status"]) == (name, "approved"), "the answer is about that step"
    now = str((await runtime.get(f"/reviews/{thread}")).json()["data"]["approvalId"])
    assert now != name, "the turn stopped again"
    # The second change of the turn is its own asking, approved by two people of its own.
    monkeypatch.setattr(ReviewStore, "approve", approve)
    url, body = f"/reviews/{thread}/decision", {"decision": "approved", "approvalId": now}
    one = await runtime.post(url, json={**body, "stepUpToken": await step_up(runtime)})
    assert one.status_code == 200, one.text
    assert (one.json()["data"]["status"], len(one.json()["data"]["approvals"])) == ("in_review", 1), one.text
    lee = {**body, "stepUpToken": await step_up(runtime, LEE)}
    two = await runtime.post(url, json=lee, headers={"X-Dev-User": LEE})
    assert two.status_code == 200, two.text
    assert two.json()["data"]["status"] != "in_review", two.text
