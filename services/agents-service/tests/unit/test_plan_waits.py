"""A plan step that stops for a person, by failure mode: a step that waits drawn failed or one that failed drawn
waiting, a step that names who does not decide or tells a reader more than its task does, a plan stored before the
reason was kept lost or drawn failed, a wait that outlives its step, and a wait drawn as over before it is."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from ops_agent_kernel import plan as planner
from ops_agent_kernel.events import ToolOutput, TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import ToolCall
from ops_agent_kernel.types import Resume, ToolGrant, TurnRequest, TurnResult
from ops_agents.activities.catalog import load_catalog
from ops_agents.api.auth import Principal
from ops_agents.api.chat_frames import as_read, seen
from ops_agents.api.chat_history import history_entry
from ops_agents.api.chat_threads import AssistantBuilder, MessageDraft
from ops_agents.api.widget_sessions import WidgetSession
from ops_agents.graphs.common import _call_data  # pyright: ignore[reportPrivateUsage]
from ops_agents.store.graphs import StoredThread
from ops_agents.store.reviews import DecisionOut
from ops_contracts.chat import PartEvent
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_object
from tests.conftest import SEED
from tests.unit.test_plan_tool import READ, SETTINGS, NoKnowledge, plan_call, plans, rows, scripted

ASK = ToolCall("ask_person", {"question": "Which day?", "fields": [{"key": "day", "label": "Day", "type": "text"}]})
WRITE = ToolGrant("send", "Mail", "Send", "write", {"type": "object", "properties": {}}, requires_approval=True)

POST = replace(WRITE, name="post", server="Notes")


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


NOT_LINKED: Json = {"error": {"code": "CONNECTION_NOT_LINKED", "message": "Sign in to Mail."}}
DOWN: Json = {"error": "The system is down."}


@pytest.mark.parametrize(
    ("output", "drawn"),
    [(NOT_LINKED, ("waiting", "Find it: waiting for you")), (DOWN, ("failed", "Find it: not finished"))],
    ids=["a sign-in card", "a failed call"],
)
def test_the_old_words_are_a_wait_only_beside_a_card_that_asks_the_person(output: Json, drawn: tuple[str, str]) -> None:
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m1", role="assistant", content="", at="t"))
    call: Json = {"id": "c0", "tool": "find_mail", "server": "Mail", "input": {}, "status": "error", "output": output}
    builder.apply("tool_call", call)
    builder.apply("tool_call", _plan_call({"title": "Find it: waiting for you", "state": "failed"}))
    [part] = builder.message.parts or []
    assert _first(part.wire()) == drawn


FIND_MAIL = ToolGrant("find_mail", "Mail", "Find mail", "read", {"type": "object", "properties": {}})


class Systems:
    """Mail asks for a sign-in until `mail` says what it answers; Ops AI answers each search with the next of
    `answers`."""

    def __init__(self, *answers: bool, mail: ToolOutcome | None = None) -> None:
        self.answers, self.mail = [*answers], mail

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        if tool == FIND_MAIL.name:
            return self.mail or ToolOutcome(False, NOT_LINKED, asks_person=True)
        ok = self.answers.pop(0)
        return ToolOutcome(ok, {"cases": []} if ok else DOWN)


async def _last_drawn(tools: Systems, *responses: list[ToolCall] | str) -> list[Any]:
    model, _ = scripted(*responses)
    settings = replace(SETTINGS, max_tool_calls=4)
    req = TurnRequest("t1", "r1", settings, [READ, FIND_MAIL], user_turn="Find it.")
    events = [e async for e in run_turn(req, KernelPorts(model=model, tools=tools, knowledge=NoKnowledge()))]
    calls = [cast(Any, e).call for e in events if getattr(getattr(e, "call", None), "tool", "") == "plan"]
    return [(r["title"], r["state"]) for r in rows(calls[-1].view["part"])]


def _search(q: str) -> ToolCall:
    return ToolCall("find_cases", {"q": q})


async def test_a_step_that_fails_after_a_sign_in_step_was_done_does_not_wait_for_the_person() -> None:
    drawn = await _last_drawn(
        Systems(True, False),
        [plan_call("doing", "todo"), ToolCall("find_mail", {})],
        [_search("a")],
        [_search("b")],
        "It is down.",
    )
    assert drawn == [("Step 1", "done"), ("Step 2: not finished", "failed")]


async def test_a_step_is_not_failed_by_a_call_of_the_step_before_it() -> None:
    drawn = await _last_drawn(
        Systems(False, True), [plan_call("doing", "todo"), _search("a")], [_search("b")], "One case is open."
    )
    assert drawn == [("Step 1", "done"), ("Step 2", "done")]


async def test_a_read_beside_the_call_that_asks_for_a_sign_in_does_not_finish_the_step() -> None:
    drawn = await _last_drawn(
        Systems(True), [plan_call("doing", "todo"), _search("a"), ToolCall("find_mail", {})], "Sign in to Mail."
    )
    assert drawn == [("Step 1: waiting for you", "waiting"), ("Step 2", "pending")]


async def _reply_after(
    before: list[MessageDraft],
    *responses: list[ToolCall] | str,
    tools: Systems | None = None,
    resume: Resume | None = None,
    stop: bool = False,
) -> tuple[MessageDraft, TurnResult, list[str]]:
    """The chat's next reply as it is stored, on the plan the reply before it left in its stored message; with its
    turn's result and the instructions the model was sent. `stop`: the person stops it once its calls are back."""
    model, told = scripted(*responses)
    carried = cast(Json | None, history_entry(before[-1]).get("plan")) if before else None
    asked = f"t{len(before)}"
    settings = replace(SETTINGS, max_tool_calls=4)
    req = TurnRequest(
        asked,
        asked,
        settings,
        [READ, FIND_MAIL, WRITE, POST],
        user_turn=None if resume else "Go on.",
        resume=resume,
        carried_plan=carried,
    )

    async def stopped() -> bool:
        return stop and len(told) > 0

    ports = KernelPorts(model=model, tools=tools or Systems(True, True), knowledge=NoKnowledge(), stop=stopped)
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id=asked, role="assistant", content="", at="t"))
    async for e in run_turn(req, ports):
        if isinstance(e, ToolOutput):
            builder.apply("tool_call", _call_data(e.call))
        if isinstance(e, TurnFinished):
            builder.message.content = e.result.text
            return builder.message, e.result, told
    raise AssertionError("the reply did not end")


async def _asked_to_sign_in() -> MessageDraft:
    first, _, _ = await _reply_after([], [plan_call("doing", "todo"), ToolCall("find_mail", {})], "Sign in to Mail.")
    assert _plan(first) == [("Step 1: waiting for you", "waiting"), ("Step 2", "pending")]
    return first


def _plan(message: MessageDraft) -> list[tuple[str, str]]:
    return [(str(r["title"]), str(r["state"])) for p in message.parts or [] for r in rows(p.wire())]


async def test_the_sign_in_step_kept_in_a_stored_message_is_done_by_the_next_reply_that_reads_the_app() -> None:
    first = await _asked_to_sign_in()
    mail = Systems(True, mail=ToolOutcome(True, {"mail": []}))
    second, _, told = await _reply_after([first], [ToolCall("find_mail", {})], [_search("a")], "Done.", tools=mail)
    assert "Step 1: waiting" not in told[0], "the wait is no part of the step's title"
    assert _plan(second) == [("Step 1", "done"), ("Step 2", "done")]


@pytest.mark.parametrize(
    "responses", [["It is sunny."], [[_search("a")], "One case is open."]], ids=["an answer", "a read of another app"]
)
async def test_a_plan_that_waits_for_a_sign_in_is_not_carried_past_a_reply_about_something_else(
    responses: list[Any],
) -> None:
    first = await _asked_to_sign_in()
    second, _, _ = await _reply_after([first], *responses)
    assert _plan(second)[0] == ("Step 1: waiting for you", "waiting"), "nobody signed in"
    third, _, told = await _reply_after([first, second], "It is sunny there too.")
    assert "Plan in progress" not in told[0] and _plan(third) == []
    fourth, _, _ = await _reply_after(
        [first, second, third], [plan_call("doing", title="Count the cases"), _search("b")], "One case is open."
    )
    assert _plan(fourth) == [("Step 1", "done")], "a new plan of its own"


async def test_an_approval_for_another_app_does_not_finish_the_sign_in_step() -> None:
    first = await _asked_to_sign_in()
    second, paused, _ = await _reply_after([first], [ToolCall("post", {})])
    assert paused.interrupt is not None
    assert _plan(second)[0] == ("Step 1: waiting for you", "waiting"), "the approval is not what the step waits for"
    for decision in ("approved", "rejected"):
        resume = Resume(paused.interrupt, decision, None)
        third, _, _ = await _reply_after([first, second], "It is sent.", resume=resume)
        assert _plan(third)[0] == ("Step 1: waiting for you", "waiting"), decision


async def test_an_approval_for_the_same_app_is_what_the_sign_in_step_then_waits_for() -> None:
    first = await _asked_to_sign_in()
    second, _, _ = await _reply_after([first], [ToolCall("send", {})])
    assert _plan(second)[0] == ("Step 1: waiting for approval", "waiting")


@pytest.mark.parametrize(
    ("answered", "said"),
    [(ToolOutcome(False, {"error": "The date is not valid."}), "not finished"), (None, "waiting for you")],
    ids=["bad input", "asks again"],
)
async def test_a_sign_in_step_waits_only_until_its_app_answers(answered: ToolOutcome | None, said: str) -> None:
    first = await _asked_to_sign_in()
    second, _, _ = await _reply_after(
        [first], [ToolCall("find_mail", {})], "I could not.", tools=Systems(mail=answered)
    )
    assert _plan(second)[0][0] == f"Step 1: {said}"


async def test_a_reply_stopped_before_it_answers_leaves_the_sign_in_step_waiting() -> None:
    first = await _asked_to_sign_in()
    second, ended, _ = await _reply_after([first], [_search("a")], "Never written.", stop=True)
    assert ended.stop_reason == "cancelled"
    assert _plan(second)[0] == ("Step 1: waiting for you", "waiting")
    third, _, _ = await _reply_after([first, second], [_search("b")], "One case is open.")
    assert _plan(third)[0] == ("Step 1: waiting for you", "waiting"), "a read of another app does not sign in"


async def test_a_step_is_not_failed_by_a_call_beside_the_read_that_finished_the_step_before() -> None:
    drawn = await _last_drawn(
        Systems(False, True), [plan_call("doing", "todo"), _search("a"), _search("b")], "One case is open."
    )
    assert drawn == [("Step 1", "done"), ("Step 2", "done")]


def _reply(*steps: Json) -> MessageDraft:
    builder = AssistantBuilder(load_catalog(SEED), MessageDraft(id="m", role="assistant", content="", at="t"))
    builder.apply("tool_call", _plan_call(*steps))
    return builder.message


def _waiting(waits: str, state: str = "waiting") -> Json:
    return {"title": "Go on: waiting for you", "state": state, "waits": waits, "note": "waiting for you"}


async def _read_before(first: MessageDraft, *replies: MessageDraft) -> tuple[str, str]:
    """The first reply's step, read back once the person typed something and `replies` followed."""
    rt = cast(Any, SimpleNamespace(team_names=None))
    row = StoredThread.model_construct(id="t1", team_id="team_ops", meta={"ownerEmail": MAYA.email})
    typed = MessageDraft(id="u", role="user", content="What is the weather?", at="t")
    [read, *_] = await as_read(rt, MAYA, row, [first, typed, *replies])
    [part] = read.parts or []
    return _first(part.wire())


NEXT = "Go on: continued in the next reply"


@pytest.mark.parametrize(
    ("step", "later", "drawn"),
    [
        (_waiting("answer"), "running", ("done", NEXT)),
        (_waiting("answer", "running"), "running", ("running", NEXT)),
        (_waiting("account"), None, ("waiting", "Go on: waiting for you")),
        (_waiting("account"), "running", ("waiting", "Go on: waiting for you")),
        (_waiting("account"), "done", ("done", NEXT)),
        (_waiting("account", "running"), "done", ("running", NEXT)),
    ],
    ids=["answered", "answered, its run goes on", "typed", "goes on", "signed in", "signed in, its run goes on"],
)
async def test_a_step_is_done_only_once_what_it_waited_for_came(
    step: Json, later: str | None, drawn: tuple[str, str]
) -> None:
    replies = [_reply({"title": "Go on", "state": later})] if later else []
    assert await _read_before(_reply(step), *replies) == drawn


@pytest.mark.parametrize(
    ("later", "state"),
    [({"title": "Go on", "state": "done"}, "done"), ({"title": "Go on: not finished", "state": "failed"}, "failed")],
)
async def test_an_approved_step_whose_call_then_failed_is_not_drawn_done(later: Json, state: str) -> None:
    approved: Json = {"title": "Go on: approved", "state": "done"}
    assert await _read_before(_reply(approved), _reply(later)) == (state, "Go on: approved")


@pytest.mark.parametrize(
    ("decision", "going", "drawn"),
    [
        ("approved", False, ("done", "Send: approved")),
        ("rejected", False, ("failed", "Send: not approved")),
        ("approved", True, ("running", "Send: approved")),
        ("rejected", True, ("running", "Send: not approved")),
    ],
)
def test_the_decision_ends_the_wait_of_the_step(decision: str, going: bool, drawn: tuple[str, str]) -> None:
    row: Json = {"title": "Send: waiting for approval", "waits": "approval", "note": "waiting for approval"}
    message = _reply({**row, "state": "running" if going else "waiting"})
    decided = DecisionOut.model_construct(decision=decision, decided_by="Priya", reason=None)
    builder = AssistantBuilder(load_catalog(SEED), message, decisions={"i1": decided})
    builder.apply("waiting_review", {"id": "i1", "payload": {"tool": "send", "review_id": "REV-1", "input": {}}})
    [part] = builder.message.parts or []
    assert _first(part.wire()) == drawn
    assert not {"waits", "note", "decider"} & rows(part.wire())[0].keys()
