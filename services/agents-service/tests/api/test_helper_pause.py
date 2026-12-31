"""A pause inside a helper or a handed-over turn, by the failure modes of the acceptance table
(docs/design/agents-v2/automatic-mode-and-loop-kinds.md, row 7, and "A pause in a turn that was handed to"): the
helper's pause is lost and the asking turn answers without it, and the answer after an approval is lost from the
history of the agent the conversation was handed to."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from ops_agents.activities.catalog import SpecLoop
from ops_agents.api import hitl_facade
from ops_agents.api.runs import config, pending, resolve
from ops_agents.store.tenancy import tenant_scope
from tests.api.test_action_roles import ADMIN, REVIEWER, VIEWER
from tests.api.test_team_default_agent import (
    URL,
    Stack,
    ask,
    say,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    start,
)
from tests.engine.test_lifecycle_rights import TENANT

HOLD = "Place a 24-hour hold on wire W-88213"
DOCUMENT = 'call request_document {"customerId": "C-1042", "document": "proof of address", "reason": "Moved"}'


async def _reviewed(c: Any, thread: str) -> tuple[str, str]:
    """The title and the agent a waiting change is reviewed under, the same in the list and on its own page."""
    listed = (await c.get("/reviews", params={"view": "open"}, headers=REVIEWER)).json()["data"]["data"]
    (row,) = [r for r in listed if r["id"] == thread]
    page = (await c.get(f"/reviews/{thread}", headers=REVIEWER)).json()["data"]
    assert (row["title"], row["origin"]) == (page["title"], page["origin"]), (row, page)
    return page["title"], page["origin"]["agentName"]


async def _approve(c: Any, thread: str) -> None:
    up = await c.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers=REVIEWER)
    assert up.status_code == 200, up.text
    body = {"decision": "approved", "stepUpToken": up.json()["data"]["token"]}
    ran = await c.post(f"/reviews/{thread}/decision", json=body, headers=REVIEWER)
    assert ran.status_code == 200, ran.text


async def _values(rt: Any, thread: str) -> tuple[dict[str, Any], list[Any]]:
    _, graph = await resolve(rt, thread)
    snap = await graph.aget_state(config(thread))
    return dict(snap.values), pending(snap)


async def test_a_helpers_pause_pauses_the_asking_turn_and_its_approval_resumes_both(stack: Stack) -> None:  # noqa: F811
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    thread = (await start(c, VIEWER))["id"]
    await say(c, thread, ask("ag_fraud", HOLD), VIEWER)
    _, waiting = await _values(rt, thread)
    assert waiting, "the asking turn waits on the helper's review"
    nested = cast(dict[str, Any], cast(dict[str, Any], waiting[0]["payload"]).get("nested") or {})
    helper = str(nested.get("threadId") or "")
    assert helper and (await _values(rt, helper))[1], waiting[0]["payload"]
    listed = (await c.get("/reviews", params={"view": "open"}, headers=REVIEWER)).json()["data"]["data"]
    # The queue lists the write once, on the conversation the person asked in.
    assert [r["id"] for r in listed if r["id"] in (thread, helper)] == [thread], listed
    # Approved where the person is asked: on the asking thread, which hands the decision to the helper's write.
    await _approve(c, thread)
    assert not (await _values(rt, helper))[1], "the helper's write ran"
    after, still = await _values(rt, thread)
    assert not still, "the asking turn went on once the helper answered"
    results = cast(list[dict[str, Any]], after.get("tool_results") or [])
    answered = [r for r in results if r["tool"] == "agent__ag_fraud"]
    assert answered and answered[-1]["output"]["status"] == "answered", after.get("tool_results")
    assert rt.graph_store is not None
    with tenant_scope(TENANT):
        children = [t for t in await rt.graph_store.thread_rows("agent_wrapper") if t.parent_thread_id == thread]
    assert len(children) == 1, "one helper thread for the one call"


@pytest.mark.parametrize("named", ["ag_dispute", "ag_branch"], ids=["another agent", "the agent it started on"])
async def test_the_agent_a_person_names_after_a_hand_over_answers_their_next_message(
    stack: Stack,  # noqa: F811
    named: str,
) -> None:
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    at = next(i for i, a in enumerate(rt.catalog.agents) if a.id == "ag_branch")
    rt.catalog.agents[at] = rt.catalog.agents[at].model_copy(
        update={"loop": SpecLoop(kind="swarm"), "handoffs": ["ag_fraud"]}
    )
    thread = (await start(c, VIEWER))["id"]
    await say(c, thread, f'call hand_over {{"agentId": "ag_fraud", "message": "{HOLD}"}}', VIEWER)
    assert (await _values(rt, thread))[1], "the agent handed to waits for an approval"
    url = f"/v1/chat/threads/{thread}"
    assert (await c.patch(url, json={"agentId": named}, headers=VIEWER)).status_code == 200
    # Its change still waits, and is finished by the agent that asked for it.
    await _approve(c, thread)
    after, still = await _values(rt, thread)
    fraud = after["loop_states"]["ag_fraud"]
    assert not still and fraud[-1] == {"role": "assistant", "content": after["reply"]}, after["loop_states"]
    finished = (await c.get(url, headers=VIEWER)).json()["data"]["messages"][-1]
    assert finished["agentId"] == "ag_fraud", finished
    before = len(after["loop_states"].get(named, []))
    for sent in (1, 2):
        await say(c, thread, "Hello", VIEWER)
        states = (await _values(rt, thread))[0]["loop_states"]
        assert (len(states.get(named, [])), states["ag_fraud"]) == (before + 2 * sent, fraud), states
        reply = (await c.get(url, headers=VIEWER)).json()["data"]["messages"][-1]
        assert reply["agentId"] == named, reply
    if named == "ag_branch":
        # Handed over again, with nobody named since: the agent handed to goes on answering.
        await say(c, thread, 'call hand_over {"agentId": "ag_fraud", "message": "Hello"}', VIEWER)
        await say(c, thread, "Hello", VIEWER)
        states = (await _values(rt, thread))[0]["loop_states"]
        assert len(states["ag_fraud"]) == len(fraud) + 4, states


async def test_an_approval_in_a_handed_over_turn_answers_from_the_agent_handed_to(stack: Stack) -> None:  # noqa: F811
    c, rt = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    at = next(i for i, a in enumerate(rt.catalog.agents) if a.id == "ag_branch")
    rt.catalog.agents[at] = rt.catalog.agents[at].model_copy(
        update={"loop": SpecLoop(kind="swarm"), "handoffs": ["ag_fraud"]}
    )
    thread = (await start(c, VIEWER))["id"]
    await say(c, thread, f'call hand_over {{"agentId": "ag_fraud", "message": "{HOLD}"}}', VIEWER)
    before, waiting = await _values(rt, thread)
    assert waiting and before["active_agent"] == "ag_fraud", before.get("reply")
    # Whoever approves reads which agent asked, not which one the chat started on.
    fraud = "Wire Fraud Sentinel"
    assert await _reviewed(c, thread) == (f"Run place_wire_hold for {fraud}", fraud)
    # A pause that does not hold its agent is reviewed without one in the title.
    assert rt.graph_store is not None
    with tenant_scope(TENANT):
        row = await rt.graph_store.thread_row(thread)
        assert row is not None
        held = {k: v for k, v in cast(dict[str, Any], waiting[0]["payload"]).items() if k != "agent_name"}
        old = await hitl_facade.review_view(rt, row.model_dump(), {**waiting[0], "payload": held}, datetime.now(UTC))
    assert old["title"] == "Run place_wire_hold", old["title"]
    await _approve(c, thread)
    after, still = await _values(rt, thread)
    assert not still and after["reply"], after.get("reply")
    own = after["loop_states"]["ag_fraud"]
    assert own[-1] == {"role": "assistant", "content": after["reply"]}, own
    # Each reply names the agent that wrote it, as it is sent and when read again. One that two agents wrote names the
    # first, and its hand-over line says who answers from there.
    events = await say(c, thread, "Hello", VIEWER)
    sent = events[-1]["message"]
    read = (await c.get(f"/v1/chat/threads/{thread}", headers=VIEWER)).json()["data"]["messages"]
    replies = [m for m in read if m["role"] == "assistant"]
    assert [m["agentId"] for m in replies] == ["ag_branch", "ag_fraud", "ag_fraud"], replies
    assert [h["to"] for h in replies[0]["turn"]["handoffs"]] == ["ag_fraud"], replies[0]
    assert (sent["agentId"], sent["agentName"]) == ("ag_fraud", replies[-1]["agentName"]), sent
    assert replies[-1]["agentName"] != replies[0]["agentName"], replies
    # The agent handed to asks a helper, whose change waits: it is asked for the agent that asked the helper.
    at = next(i for i, a in enumerate(rt.catalog.agents) if a.id == "ag_fraud")
    own_tools = rt.catalog.agents[at].tools
    rt.catalog.agents[at] = rt.catalog.agents[at].model_copy(update={"tools": [*own_tools, "agent:ag_dispute"]})
    await say(c, thread, ask("ag_dispute", DOCUMENT), VIEWER)
    title, asked_in = await _reviewed(c, thread)
    assert title.endswith(f" for {fraud}, asked by Card Dispute Resolver") and asked_in == fraud, title
    shown = (await c.get(f"/v1/chat/threads/{thread}", headers=VIEWER)).json()["data"]["messages"][-1]["widgets"]
    (card,) = [w for w in shown if w["kind"] == "approval"]
    assert card["summary"].startswith(f"Card Dispute Resolver asks for this, for {fraud}."), card
