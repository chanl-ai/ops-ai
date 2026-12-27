"""A plan step that stops for a person, by failure mode: a step that waits drawn failed or one that failed drawn
waiting, a step that names who does not decide or tells a reader more than its task does, and a plan stored before the
reason was kept lost or drawn failed."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from ops_agent_kernel import plan as planner
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import ToolCall
from ops_agent_kernel.types import Resume, ToolGrant, TurnRequest
from ops_agents.activities.catalog import load_catalog
from ops_agents.api.auth import Principal
from ops_agents.api.chat_frames import seen
from ops_agents.api.chat_threads import AssistantBuilder, MessageDraft
from ops_agents.api.widget_sessions import WidgetSession
from ops_agents.store.graphs import StoredThread
from ops_contracts.chat import PartEvent
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_object
from tests.conftest import SEED
from tests.unit.test_plan_tool import READ, SETTINGS, NoKnowledge, plan_call, plans, rows, scripted

ASK = ToolCall("ask_person", {"question": "Which day?", "fields": [{"key": "day", "label": "Day", "type": "text"}]})
WRITE = ToolGrant("send", "Mail", "Send", "write", {"type": "object", "properties": {}}, requires_approval=True)


class Broken:
    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        return ToolOutcome(False, {"error": "The system is down."})


async def _question() -> tuple[str, str]:
    model, _ = scripted([plan_call("doing", "todo"), ASK])
    req = TurnRequest("t1", "r1", SETTINGS, [READ], user_turn="Book it.", asker="Ana")
    _, drawn = await plans(model, req)
    return _first(drawn[-1])


async def _refused() -> tuple[str, str]:
    model, _ = scripted([plan_call("doing", "todo"), ToolCall("send", {})])
    paused, _ = await plans(model, TurnRequest("t1", "r1", SETTINGS, [READ, WRITE], user_turn="Send it."))
    assert paused.interrupt is not None
    after, _ = scripted("I did not send it.")
    resume = Resume(paused.interrupt, "rejected", "Not today")
    _, drawn = await plans(after, TurnRequest("t2", "r2", SETTINGS, [READ, WRITE], resume=resume))
    return _first(drawn[-1])


async def _failed_call() -> tuple[str, str]:
    model, _ = scripted([plan_call("doing", "todo"), ToolCall("find_cases", {"q": "x"})], "It is down.")
    ports = KernelPorts(model=model, tools=Broken(), knowledge=NoKnowledge())
    events = [e async for e in run_turn(TurnRequest("t1", "r1", SETTINGS, [READ], user_turn="Find it."), ports)]
    calls = [cast(Any, e).call for e in events if getattr(getattr(e, "call", None), "tool", "") == "plan"]
    drawn: list[Json] = [call.view["part"] for call in calls]
    return _first(drawn[-1])


def _first(part: Any) -> tuple[str, str]:
    [row, *_] = rows(part)
    return str(row["state"]), str(row["title"])


@pytest.mark.parametrize(
    ("ends", "drawn"),
    [
        (_question, ("waiting", "Step 1: waiting for you")),
        (_refused, ("failed", "Step 1: not approved")),
        (_failed_call, ("failed", "Step 1: not finished")),
    ],
)
async def test_a_step_is_drawn_waiting_only_while_a_person_is_asked(ends: Any, drawn: tuple[str, str]) -> None:
    assert await ends() == drawn


OPS = "Operations"
MAYA = Principal("Maya", "maya@bank.example", "team_ops", "tn_1", role="approver", team_ids=("team_ops",))
OTHER = Principal("Omar", "omar@bank.example", "team_ops", "tn_1", role="approver", team_ids=("team_ops",))
VISITOR = WidgetSession(
    deployment_id="wd",
    origin="http://shop.example",
    tenant_id="tn_1",
    team_id="team_ops",
    email=MAYA.email,
    name=MAYA.name,
    sub=MAYA.email,
).principal()


@pytest.mark.parametrize(
    ("payload", "reader", "words"),
    [
        ({"ask_first": True}, MAYA, "waiting for your approval"),
        ({"ask_first": True}, OTHER, "waiting for the person who asked to approve"),
        ({"reviewers": OPS}, MAYA, "waiting for Operations to approve"),
        ({"reviewers": OPS}, VISITOR, "waiting for a reviewer to approve"),
        ({"reviewers": "Fraud Operations"}, MAYA, "waiting for a reviewer to approve"),
        ({"reviewers": OPS, "reviewer_role": "lead"}, MAYA, "waiting for a reviewer to approve"),
        ({"reviewers": OPS, "nested": {"threadId": "t2"}}, MAYA, "waiting for a reviewer to approve"),
    ],
    ids=["the asker", "asker, read by another", "the team", "a website visitor", "card differs", "a role", "a helper"],
)
async def test_a_waiting_step_names_only_who_the_check_asks_and_the_task_shows(
    payload: Json, reader: Principal, words: str
) -> None:
    async def name(_team: str) -> str:
        return OPS

    rt = cast(Any, SimpleNamespace(team_names=SimpleNamespace(name=name)))
    row = StoredThread.model_construct(id="t1", team_id="team_ops", meta={"ownerEmail": MAYA.email})
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    builder.apply("tool_call", _plan_call({"title": "Send: waiting for your approval", "state": "failed"}))
    interrupt: Json = {"id": "i1", "payload": {"tool": "send", "review_id": "REV-1", "input": {}, **payload}}
    frames = builder.apply("waiting_review", interrupt)
    parts = [f for f in frames if isinstance(f, PartEvent)] or [PartEvent(part=(builder.message.parts or [])[0])]
    shown = await seen(rt, reader, row, parts[-1])
    assert isinstance(shown, PartEvent)
    [step] = rows(shown.part.wire())
    assert (step["title"], step["state"]) == (f"Send: {words}", "waiting")
    assert "decider" not in step, "what the check reads stays on the server"


def _plan_call(*steps: Json) -> Json:
    part: Json = {"type": "widget", "id": "", "shape": "steps", "data": [*steps], "hint": {"title": "Send it"}}
    return {"id": "c1", "tool": "plan", "server": "kernel", "input": {}, "status": "ok", "view": {"part": part}}


async def test_a_plan_stored_with_the_old_words_opens_waiting_and_goes_on() -> None:
    old = _plan_call(
        {"title": "Read it", "state": "done"},
        {"title": "Send it: waiting for your approval", "state": "failed"},
        {"title": "Tell them", "state": "pending"},
    )
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    builder.apply("tool_call", old)
    [part] = builder.message.parts or []
    assert [r["state"] for r in rows(part.wire())] == ["done", "waiting", "pending"], "it opens waiting"
    carried = planner.from_part(json_object(part.wire()))
    assert carried is not None
    model, _ = scripted([ToolCall("find_cases", {"q": "x"})], "Finished.")
    req = TurnRequest("t2", "r2", SETTINGS, [READ], user_turn="Go on.", carried_plan=cast(Json, carried))
    _, drawn = await plans(model, req)
    seen_now = [[(r["title"], r["state"]) for r in rows(p)] for p in (drawn[0], drawn[-1])]
    assert seen_now[0] == [("Read it", "done"), ("Send it", "running"), ("Tell them", "pending")]
    assert [state for _, state in seen_now[1]] == ["done", "done", "done"], seen_now[1]
