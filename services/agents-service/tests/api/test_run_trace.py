"""The run trace, by its one failure mode (automatic-mode-and-loop-kinds.md, row 8): the mode a trace shows differs
from the mode the run's stream sent."""

from __future__ import annotations

from typing import Any, cast

from httpx import AsyncClient

from ops_agents.activities.catalog import SpecLoop, load_catalog
from ops_agents.api.chat_threads import AssistantBuilder, MessageDraft
from ops_agents.api.deps import Runtime
from tests.api.test_action_roles import VIEWER
from tests.api.test_ask_first_chat import (
    chat,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.api.test_chat_owner_only import chat_with_a_run
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.api.test_write_approval_policy import WRITE, person
from tests.conftest import SEED, sse_events


async def test_the_traces_mode_steps_equal_the_mode_events_of_the_same_run(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    thread, run = await chat_with_a_run(c)
    log = await c.get(f"/v1/threads/{thread}/runs/{run}/events?follow=false", headers=VIEWER)
    # A conversation's log reads back as its chat frames, so the mode steps are its chat.mode envelopes.
    sent: list[dict[str, Any]] = [e["data"] for e in sse_events(log.text) if e.get("event") == "chat.mode"]
    trace = await c.get(f"/v1/threads/{thread}/runs/{run}/trace", headers=VIEWER)
    assert trace.status_code == 200, trace.text
    shown = trace.json()["data"]["modes"]
    assert sent, "the run streamed no mode"
    assert [(m["mode"], m["reason"], m["fixed"]) for m in shown] == [(m["mode"], m["reason"], m["fixed"]) for m in sent]
    # Why the turn ended, as the kernel named it: an answer is `final`, never the run's status.
    assert trace.json()["data"]["stopReason"] == "final", trace.json()["data"]


async def test_a_planned_change_streams_its_plan_before_the_write_and_done_names_the_modes(
    chat: AsyncClient,  # noqa: F811
) -> None:
    james = person("usr_james", ["team_ops"], role="approver")
    made = await chat.post("/chat/threads", json={"agentId": "ag_dispute", "kbIds": []}, headers=james)
    thread = str(made.json()["data"]["id"])
    sent = await chat.post(
        f"/chat/threads/{thread}/messages", json={"content": WRITE}, headers={**james, "Accept": "text/event-stream"}
    )
    events = sse_events(sent.text)
    kinds = [e["type"] for e in events]
    plan = next(e for e in events if e["type"] == "plan")
    assert plan["steps"] and {s["status"] for s in plan["steps"]} <= {"pending", "doing", "done", "skipped"}, plan
    # The held write is the first frame that names it; the plan comes before it.
    write = next(i for i, e in enumerate(events) if e.get("call", {}).get("name") == "request_document")
    assert kinds.index("plan") < write, kinds
    done = next(e for e in events if e["type"] == "done")
    assert [m["mode"] for m in done["modes"]] == [e["mode"] for e in events if e["type"] == "mode"], done["modes"]
    assert "plan" in [m["mode"] for m in done["modes"]], done["modes"]


async def test_a_planned_turn_reloads_with_its_blocks_and_its_trace_names_its_loop_version_and_kind(
    chat: AsyncClient,  # noqa: F811
) -> None:
    """The mode, plan and run id a turn streamed come back on the reloaded reply, so they survive a reload; its trace
    names the loop and agent version it ran, and `kind` filters the steps on the server (k-console.html, tests 4, 8)."""
    james = person("usr_james", ["team_ops"], role="approver")
    made = await chat.post("/chat/threads", json={"agentId": "ag_dispute", "kbIds": []}, headers=james)
    thread = str(made.json()["data"]["id"])
    sent = await chat.post(
        f"/chat/threads/{thread}/messages", json={"content": WRITE}, headers={**james, "Accept": "text/event-stream"}
    )
    events = sse_events(sent.text)
    plans = [e for e in events if e["type"] == "plan"]
    first_mode = next(e for e in events if e["type"] == "mode")
    reply = (await chat.get(f"/chat/threads/{thread}", headers=james)).json()["data"]["messages"][-1]
    turn = reply["turn"]
    assert (turn["mode"]["mode"], turn["mode"]["reason"]) == (first_mode["mode"], first_mode["reason"]), turn
    assert turn["plan"]["steps"] == plans[-1]["steps"] and turn["plan"]["revision"] == plans[-1]["revision"], turn
    run = reply["runId"]
    whole = (await chat.get(f"/v1/threads/{thread}/runs/{run}/trace", headers=james)).json()["data"]
    assert whole["loop"] and isinstance(whole["agentVersion"], int), whole
    tools = (await chat.get(f"/v1/threads/{thread}/runs/{run}/trace?kind=tool", headers=james)).json()["data"]
    assert tools["steps"] and {s["kind"] for s in tools["steps"]} == {"tool"}, tools["steps"]
    assert len(tools["steps"]) < len(whole["steps"]), "the filter left every step in"


async def test_a_plan_for_review_waits_until_someone_other_than_the_asker_approves_it(
    chat: AsyncClient,  # noqa: F811
) -> None:
    """Plan review on and the two-person rule on: the turn stops at its plan as an approval card and runs nothing, the
    person who asked may not decide it, a holder of reviews.decide approves it and the turn goes on (k-console.html,
    test 12)."""
    rt = cast(Runtime, cast(Any, chat)._transport.app.state.runtime)
    at = next(i for i, a in enumerate(rt.catalog.agents) if a.id == "ag_dispute")
    rt.catalog.agents[at] = rt.catalog.agents[at].model_copy(
        update={"loop": SpecLoop.model_validate({"kind": "plan_execute", "reviewPlan": True})}
    )
    james, maya = person("usr_james", ["team_ops"]), person("usr_maya", ["team_ops"])
    made = await chat.post("/chat/threads", json={"agentId": "ag_dispute", "kbIds": []}, headers=james)
    thread = str(made.json()["data"]["id"])
    sent = await chat.post(
        f"/chat/threads/{thread}/messages", json={"content": WRITE}, headers={**james, "Accept": "text/event-stream"}
    )
    events = sse_events(sent.text)
    cards = [e["widget"] for e in events if e["type"] == "widget" and e["widget"]["kind"] == "approval"]
    assert len(cards) == 1, [e["type"] for e in events]
    assert not any(e.get("call", {}).get("name") == "request_document" for e in events), "a step ran before review"
    url = f"/chat/threads/{thread}/messages/{events[0]['messageId']}/widgets/{cards[0]['id']}/actions"
    own = await chat.post(url, json={"type": "approve"}, headers=james)
    assert (own.status_code, own.json()["error"]["code"]) == (403, "own_request"), own.text
    approved = await chat.post(url, json={"type": "approve"}, headers=maya)
    assert approved.status_code == 200, approved.text
    messages: list[dict[str, Any]] = (await chat.get(f"/chat/threads/{thread}", headers=james)).json()["data"][
        "messages"
    ]
    calls = [str(c["name"]) for m in messages for c in cast(list[dict[str, Any]], m.get("toolCalls") or [])]
    assert "request_document" in calls, calls
    assert any(cast(dict[str, Any], m.get("turn") or {}).get("plan") for m in messages), "the plan was not kept"


def test_a_plan_step_names_the_runs_it_started_on_the_frame_and_on_the_stored_turn() -> None:
    """The kernel's plan step lists the workflow runs it started; the plan a reply streams and keeps dropped them, so
    a reader could not tell which runs a step waits on. A step that started none lists none."""
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    steps = [{"title": "Start the review", "status": "doing", "runs": ["wfrun_a"]}, {"title": "Tell the customer"}]
    [frame] = builder.apply("plan", {"title": "Plan", "steps": steps, "revision": 1})
    turn = builder.message.turn
    assert turn is not None and turn.plan is not None, turn
    for where, plan in (("frame", frame), ("stored turn", turn.plan)):
        waits, free = plan.model_dump(mode="json", by_alias=True)["steps"]
        assert waits.get("runs") == ["wfrun_a"], f"the {where}'s step lost the run it started: {waits}"
        assert not free.get("runs"), f"the {where}'s step names a run it never started: {free}"
