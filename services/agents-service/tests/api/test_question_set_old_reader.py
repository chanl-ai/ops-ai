"""A conversation a newer server wrote, read by this one while both run, by failure mode: a set of questions the reader
cannot draw; a plan that waits read as one that may go ahead; an answer kept with its reply that leaves the person's
message empty; and a stored input whose new keys stop the reply that runs it."""

from __future__ import annotations

from typing import Any, cast

import pytest

from ops_agent_kernel import ask as asking
from ops_agent_kernel import plan as planner
from ops_agent_kernel.contract import LoopRefused
from ops_agent_kernel.testing import Answer
from ops_agent_kernel.types import Plan
from ops_agents.store.events import EventLog, thread_events
from ops_agents.store.graphs import graph_runs
from ops_service_kit.http import Json
from tests import conftest
from tests.api.test_action_roles import VIEWER
from tests.api.test_ask_person import _asked  # pyright: ignore[reportPrivateUsage] - the same asking turn, kept once
from tests.api.test_team_default_agent import (
    Stack,
    say,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)

ASKED: Json = {
    "question": "Two things before I move the visit.",
    "questions": [
        {
            "key": "day",
            "question": "Which day suits him?",
            "choices": [
                {"label": "Thursday", "detail": "The branch closes at 7", "suggested": True},
                {"label": "Friday"},
            ],
        },
        {
            "key": "tell",
            "question": "Who should be told?",
            "choices": [{"label": "The client"}, {"label": "The branch"}],
            "many": True,
        },
    ],
}
PICKS: list[Json] = [{"key": "day", "choices": ["Friday"]}, {"key": "tell", "decide": True}]
PLAN: Plan = {"title": "Move the visit", "steps": [{"title": "Move it to Friday", "status": "todo"}]}
# How a plan that waits for Start is kept: under a name of its own, so it is never read as the open plan.
WAITING: Json = {"waitingPlan": {**planner.part(PLAN), "goal": "The visit is on Friday", "changes": ["move_visit"]}}


async def test_a_conversation_a_newer_server_wrote_is_read_and_goes_on(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, rt = stack
    store = rt.graph_store
    assert store is not None
    thread, card, _ = await _asked(c)
    log = EventLog(store.engine)
    events = await log.for_threads([thread])
    [asked] = [e for e in events if e.type == "tool_call" and cast(dict[str, Any], e.data).get("view")]
    call = cast(dict[str, Any], asked.data)
    drawn, _ = asking.given_set(ASKED)
    assert drawn is not None
    async with store.engine.begin() as tx:
        await tx.execute(
            thread_events.update()
            .where(thread_events.c.id == asked.id)
            .values(data={**call, "view": {"question": drawn}})
        )

    # The answer's reply fails once, so that the run below starts from the input as the newer server stored it.
    answered = asking.answer_text(cast(list[Any], drawn["questions"]), PICKS)
    inner, failing = conftest.scripted, [True]

    def fails_once(messages: list[Json], tools: list[Json]) -> Answer:
        if failing and answered in conftest.last_user_text(messages):
            failing.clear()
            raise LoopRefused(429, {"code": "rate_limited"})
        return inner(messages, tools)

    monkeypatch.setattr(conftest, "scripted", fails_once)
    await say(c, thread, answered, VIEWER)
    failed = (await store.runs(thread))[-1]
    stored = cast(dict[str, Any], failed.input)
    kept = {
        "cards": True,
        "answer": {"messageId": "m_1", "widgetId": card["id"], "picks": PICKS},
        "started": {"messageId": "m_1", "planId": "wp_plan", "tools": ["move_visit"]},
        "questions_asked": [2],
    }
    async with store.engine.begin() as tx:
        await tx.execute(
            graph_runs.update()
            .where(graph_runs.c.id == failed.id)
            .values(input={**stored, "input": {**stored["input"], **kept}})
        )

    async def messages() -> list[dict[str, Any]]:
        read = await c.get(f"/v1/chat/threads/{thread}", headers=VIEWER)
        assert read.status_code == 200, read.text
        return read.json()["data"]["messages"]

    broken = (await messages())[-1]["id"]
    again = await c.post(
        f"/v1/threads/{thread}/messages/{broken}/retry",
        json={},
        headers={**VIEWER, "Accept": "text/event-stream"},
    )
    assert again.status_code == 200, again.text
    run = (await store.runs(thread))[-1]
    assert (run.kind, run.status) == ("retry", "done"), run
    assert kept.items() <= cast(dict[str, Any], run.input)["input"].items(), run.input
    plan = {**call, "id": "call_plan", "tool": planner.NAME, "input": {}, "view": WAITING}
    await log.append(thread_id=thread, team_id="team_ops", run_id=run.id, type_="tool_call", data=plan)

    _, ask, typed, reply = await messages()
    [form] = ask["widgets"]
    assert (form["id"], form["state"], form["description"]) == (card["id"], "open", ASKED["question"]), form
    assert [(f["key"], f["type"], f["options"]) for f in form["fields"]] == [
        ("day", "select", ["Thursday", "Friday"]),
        ("tell", "text", None),
    ], form
    assert (typed["role"], typed["content"], reply["role"]) == ("user", answered, "assistant"), typed
    assert reply["content"] and not reply.get("parts"), reply

    # The next message is answered from the same conversation, with no plan that may go ahead. The card's own answer is
    # not known here, so the agent reads it in the person's message.
    await say(c, thread, "Thank you.", VIEWER)
    history = cast(dict[str, Any], (await store.runs(thread))[-1].input)["input"]["history"]
    assert [h["content"] for h in history[-2:]] == [answered, reply["content"]], history
    assert history[1]["content"].endswith("Not answered on the card."), history
    assert [h for h in history if "plan" in h] == [], history
