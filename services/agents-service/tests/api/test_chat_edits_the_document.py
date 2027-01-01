"""An agent asked to change a part of the open document changes it, by failure mode. What it is told of its own edits:
the next message is sent the last reply's edit as words only, or as something it read, so it takes "Done" for how a
change is made and answers the next ask with text; a long edit is sent again whole with every message. And the check
on a message sent with a chosen part: a reply of text only, with no edit, is taken as the change; the model is asked
again without end; the first "Done" stays in the reply beside the second answer; a second try that ends badly loses the
first answer, or shows it past a guardrail; a reply that made no change is not marked so, or one that made it is; a
question back to the person, or an edit Files or a reviewer refused, is asked again; a message with no part chosen is
asked again; Stop during the second ask still edits. And what is sent again: an agent is shown calls it has no tool
for; a team's own tool of the same name is taken for the built-in one; many edits send the documents' text over and
over.

The model is scripted at its HTTP edge and tools-service is faked at its own; every test goes through the send route."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from ops_agent_kernel.testing import (
    Answer,
    Reply,
    Structured,
    ToolCall,
    tool_names,
    trailing_tool_results,
)
from ops_agent_kernel.types import TurnRequest
from ops_agents.activities.catalog import GuardrailRule
from ops_agents.api import child_runs
from ops_agents.api.chat_history import history_entry
from ops_agents.graphs import turn_requests
from ops_contracts.chat import ChatMessage
from ops_contracts.chat import ToolCall as StoredCall
from ops_service_kit.http import Json
from tests import conftest
from tests.conftest import calls_in, returned, sse_events
from tests.engine.test_wait_and_reminders import flow, wait

from . import test_whom_a_tool_call_acts_for as acting
from .role_app import ok
from .test_chat_knows_today import Seen
from .test_chat_open_document import VIEW, Chat, Library, chat_on
from .test_engine_workflow_tool import publish

EDIT = "edit_document"
# A write of another app, held for review.
OTHER = "request_document"
DOC = "file_review"
NOTE = "file_note"
ASK = "Rewrite this."
DONE = "Done, revised text: Cash is 14% of the portfolio."
# The longest edit, as JSON, that a later message is sent again as a call.
REPLAYED_CHARS = 4000


def _edit(text: str = "Cash is 14% of the portfolio.") -> ToolCall:
    reword: Json = {"op": "replace", "id": "pc_cash", "piece": {"kind": "text", "text": text}}
    return ToolCall(EDIT, {"id": DOC, "baseRevision": 3, "ops": [reword]})


@dataclass
class Shelf(Library):
    """The Files app with edit_document beside view_document: each edit it was sent, every edit refused, or every edit
    held for a reviewer."""

    edits: list[Any] = field(default_factory=list[Any])
    # What each edit call was held to, and the tools of any other call that named a limit.
    limits: list[Any] = field(default_factory=list[Any])
    strays: list[str] = field(default_factory=list[str])
    refuses: bool = False
    refused_as: str = "stale_piece"
    gated: bool = False
    loses_on_edit: str | None = None
    holds_edits: bool = False
    # A read of this document waits for the event; `reading` is set once it waits.
    held_read: tuple[str, asyncio.Event] | None = None
    # The next change of a document waits for the event, the same way.
    held_edit: asyncio.Event | None = None
    reading: asyncio.Event = field(default_factory=asyncio.Event)
    breaks_reads: bool = False
    # Parts the next edit call finds removed by someone else, and those removed so far.
    removes: set[str] = field(default_factory=set[str])
    gone: set[str] = field(default_factory=set[str])

    def handler(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        if (method, path) == ("POST", acting.CALLS):
            asked = json.loads(request.content)
            if self.held_read and asked["tool"] == "view_document" and asked["input"]["id"] == self.held_read[0]:
                release, self.held_read = self.held_read[1], None
                return cast("httpx.Response", self._later(release, request))
            if self.held_edit and asked["tool"] == EDIT:
                release, self.held_edit = self.held_edit, None
                return cast("httpx.Response", self._later(release, request))
            if "only" in asked["runContext"] and asked["tool"] != EDIT:
                self.strays.append(asked["tool"])
        if (method, path) == ("POST", acting.CALLS):
            asked = json.loads(request.content)
            if asked["tool"] == EDIT:
                self.gone |= self.removes
            named = asked["input"].get("pieces")
            if asked["tool"] == "view_document" and named and set(named) <= self.gone:
                none = {"error": "The item has none of these pieces.", "code": "not_found"}
                return httpx.Response(200, json={"success": True, "data": {"ok": False, "output": none}})
        if (method, path) == ("GET", "/v1/grantable-operations"):
            view = super().handler(request).json()["data"][0]
            edit = {**view, "name": EDIT, "description": "Change a document, deck or sheet", "access": "write"}
            edit |= {"moduleName": "Our documents"}
            other = acting._operation(OTHER)  # pyright: ignore[reportPrivateUsage]
            if self.gated:
                edit |= {"requiresApproval": True, "answer": "reviewer"}
            return httpx.Response(200, json={"success": True, "data": [view, edit, other]})
        if (method, path) == ("GET", f"/v1/tools/{EDIT}"):
            approval = {"approvers": 1, "stepUp": False} if self.gated else None
            return httpx.Response(200, json={"success": True, "data": {"access": "write", "approval": approval}})
        if (method, path) == ("GET", f"/v1/tools/{OTHER}"):
            held = {"access": "write", "approval": {"approvers": 1, "stepUp": False}}
            return httpx.Response(200, json={"success": True, "data": held})
        if (method, path) == ("POST", acting.CALLS) and json.loads(request.content)["tool"] == OTHER:
            done = {"ok": True, "output": {"reference": "DOC-1"}}
            return httpx.Response(200, json={"success": True, "data": done})
        if (method, path) == ("POST", acting.CALLS) and (sent := json.loads(request.content))["tool"] == EDIT:
            if self.refuses:
                refused = {"error": "Someone changed that piece after baseRevision.", "code": self.refused_as}
                return httpx.Response(200, json={"success": True, "data": {"ok": False, "output": refused}})
            if self.holds_edits:
                # An async transport takes a coroutine for its answer: this save is still being made.
                return cast("httpx.Response", _never())
            self.saved_in.add(str(sent["runContext"].get("turn")))
            self.edits.append(sent["input"])
            self.limits.append(sent["runContext"].get("only"))
            if self.loses_on_edit:
                self.texts.pop(self.loses_on_edit, None)
            saved = {"id": sent["input"]["id"], "revision": 4, "changed": ["pc_cash"]}
            return httpx.Response(200, json={"success": True, "data": {"ok": True, "output": saved}})
        if self.breaks_reads and self.edits and (method, path) == ("POST", acting.CALLS):
            return httpx.Response(200)
        answered = super().handler(request)
        if (method, path) == ("POST", acting.CALLS) and (read := answered.json()["data"])["ok"]:
            item = read["output"]
            item["revision"] += sum(e["id"] == item["id"] for e in self.edits) + len(self.gone)
            return httpx.Response(200, json={"success": True, "data": read})
        return answered

    async def _later(self, release: asyncio.Event, request: httpx.Request) -> httpx.Response:
        self.reading.set()
        await release.wait()
        return self.handler(request)


async def _never() -> httpx.Response:
    await asyncio.Event().wait()
    raise AssertionError


class Model(Seen):
    """Answers each request of a turn with the next of `answers`, then "Done."; keeps those requests in `turns`."""

    def __init__(self) -> None:
        super().__init__()
        self.answers: list[Answer] = []
        self.turns: list[list[Json]] = []

    def script(self, messages: list[Json], tools: list[Json]) -> Answer:
        other = super().script(messages, tools)
        if "Blocked topics:" in json.dumps(messages):
            return Structured({"topic": "none"})
        # A turn's requests offer the agent's tools, or at the step limit none but still carry the documents; what the
        # chat learns after a reply does neither.
        if EDIT not in tool_names(tools) and (tools or "<items>" not in json.dumps(messages)):
            return other
        self.turns.append(messages)
        return self.answers.pop(0) if self.answers else "Done."

    def tries(self) -> int:
        """How many times the model was asked for the reply: the requests that do not answer a tool call."""
        return sum(not trailing_tool_results(t) for t in self.turns)


Writing = tuple[Chat, Shelf, Model, FastAPI]


@pytest.fixture
async def writing(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Writing]:
    """A chat with an agent that reads and changes documents, one document on the shelf, and the model's script."""
    files, model = Shelf(), Model()
    files.texts[DOC] = "Cash is 12% of the portfolio."
    async with chat_on(files, model, monkeypatch, VIEW, EDIT) as (chat, app):
        yield chat, files, model, app


async def _stream(chat: Chat, text: str, **fields: Any) -> dict[str, Any]:
    """One message in the chat; the event its stream ended on (done or error)."""
    headers = {**chat.who, "Accept": "text/event-stream"}
    path = f"/chat/threads/{chat.thread}/messages"
    res = await chat.client.post(path, json={"content": text, **fields}, headers=headers)
    assert res.status_code == 200, res.text[:200]
    ends = [dict(e) for e in sse_events(res.text) if e.get("type") in ("done", "error")]
    return ends[-1] if ends else {"type": "no end"}


async def _send(chat: Chat, text: str, **fields: Any) -> str:
    """One message in the chat; how its stream ended."""
    return str((await _stream(chat, text, **fields))["type"])


def _change_agent(app: FastAPI, **update: Any) -> None:
    """The chat's agent with `update` in place of what it has."""
    agents = app.state.runtime.catalog.agents
    at = next(i for i, a in enumerate(agents) if a.id == acting.AGENT)
    agents[at] = agents[at].model_copy(update=update)


def _max_steps(app: FastAPI, steps: int) -> None:
    agent = app.state.runtime.catalog.agent(acting.AGENT)
    _change_agent(app, loop=agent.loop.model_copy(update={"max_steps": steps}))


async def _reply(chat: Chat) -> dict[str, Any]:
    """The chat's last reply, as a reload shows it."""
    shown = ok(await chat.client.get(f"/chat/threads/{chat.thread}", headers=chat.who))["messages"]
    return dict(next(m for m in reversed(shown) if m["role"] == "assistant"))


async def test_the_next_message_is_sent_the_last_replys_edit_as_a_call_with_its_result_and_not_as_a_read(
    writing: Writing,
) -> None:
    chat, files, model, _ = writing
    edit = _edit()
    model.answers += [Reply(tool_calls=[edit]), "Done."]
    assert await _send(chat, "Make this shorter.", openDocument=DOC) == "done"
    assert files.edits == [edit.arguments], files.edits
    model.answers += ["It reads 14% now."]
    assert await _send(chat, "What does it say now?") == "done"
    sent = model.turns[-1]
    assert calls_in(sent) == [(EDIT, edit.arguments)], calls_in(sent)
    # Its result may be cut down, and still says which document is at which revision.
    results: list[dict[str, Any]] = [r for r in returned(sent, every=True) if isinstance(r, dict)]
    assert [(r.get("id"), r.get("revision")) for r in results] == [(DOC, 4)], returned(sent, every=True)
    # The call, what it answered, then what the agent said of it.
    earlier = [m for m in sent if m.get("role") in ("assistant", "tool")]
    order = ["call" if m.get("tool_calls") else "result" if m.get("role") == "tool" else "said" for m in earlier]
    assert order == ["call", "result", "said"] and "Done." in str(earlier[-1].get("content")), earlier


async def test_an_edit_too_long_to_send_again_goes_as_a_call_that_says_its_text_was_left_out(
    writing: Writing,
) -> None:
    chat, files, model, _ = writing
    spare = REPLAYED_CHARS + 100 - len(json.dumps(_edit("").arguments))
    long = _edit("x" * spare)
    assert REPLAYED_CHARS < len(json.dumps(long.arguments)) <= REPLAYED_CHARS + 100
    model.answers += [Reply(tool_calls=[long]), "Done."]
    assert await _send(chat, "Make this longer.", openDocument=DOC) == "done"
    assert files.edits == [long.arguments], files.edits
    model.answers += ["It reads 14% now."]
    assert await _send(chat, "What does it say now?") == "done"
    sent = model.turns[-1]
    [(name, given)] = calls_in(sent)
    assert (name, given["id"]) == (EDIT, DOC) and "left out" in json.dumps(given), given
    results: list[dict[str, Any]] = [r for r in returned(sent, every=True) if isinstance(r, dict)]
    assert [(r.get("id"), r.get("revision")) for r in results] == [(DOC, 4)], results
    assert "x" * 200 not in json.dumps(sent), "the long edit's text is sent again"


PARTS: dict[str, Json] = {
    "pieces": {"pieces": ["pc_cash"], "words": "12% of the portfolio"},
    "after": {"after": "pc_cash"},
}


SKIPPED: dict[str, tuple[str, str]] = {
    "pieces": ("pieces", DONE),
    "after": ("after", DONE),
    "a claim asked as a question": ("pieces", "Done, it now says 14%, okay?"),
}


@pytest.mark.parametrize("skipped", list(SKIPPED))
async def test_a_reply_of_text_only_to_a_chosen_part_is_asked_once_more_and_only_the_last_text_is_kept(
    writing: Writing, skipped: str
) -> None:
    chat, files, model, _ = writing
    part, first = SKIPPED[skipped]
    edit = _edit()
    model.answers += [first, Reply(tool_calls=[edit]), "It reads 14% now."]
    assert await _send(chat, ASK, openDocument=DOC, selection=PARTS[part]) == "done"
    assert model.tries() == 2, f"the model was asked {model.tries()} times"
    assert files.edits == [edit.arguments], files.edits
    reply = await _reply(chat)
    assert (reply["content"].strip(), reply.get("documentUnchanged")) == ("It reads 14% now.", None), reply
    state = ok(await chat.client.get(f"/v1/threads/{chat.thread}/state", headers=chat.who))
    assert state["values"]["reply"] == "It reads 14% now.", state["values"]["reply"]


async def test_text_only_twice_ends_after_the_second_try_with_the_reply_marked_as_leaving_the_document_unchanged(
    writing: Writing,
) -> None:
    chat, files, model, _ = writing
    model.answers += [DONE, "Done, it is rewritten."]
    end = await _stream(chat, ASK, openDocument=DOC, selection=PARTS["pieces"])
    assert (end["type"], end["message"].get("documentUnchanged")) == ("done", True), end
    assert (model.tries(), len(model.turns)) == (2, 2), f"the model was asked {len(model.turns)} times"
    assert files.edits == []
    reply = await _reply(chat)
    assert not reply.get("stopped") and not reply.get("errorCode"), reply
    # The second answer as the model wrote it, from a turn that finished: nothing of the server's is added to it.
    assert (reply["content"], reply.get("documentUnchanged")) == ("Done, it is rewritten.", True), reply
    assert reply.get("model"), "the turn did not finish with an answer"
    assert await _send(chat, "Thanks.") == "done"
    sent = json.dumps(model.turns[-1])
    assert "Unchanged" not in sent and "nothing was changed" not in sent.lower(), sent


# Replies to a chosen part that are not asked again: the person is asked something, or the edit was tried and refused.
ONE_TRY: dict[str, tuple[Sequence[Answer], bool]] = {
    "a question back": (["Do you mean the paragraph on cash, or the one on fees?"], False),
    "a question back that names figures": (["Which figure should it give, 12% or 14%?"], False),
    "a choice of figures": (["12% or 14%?"], False),
    "a choice with no question word": (["Shorter, or just clearer?"], False),
    "an edit Files refused": ([Reply(tool_calls=[_edit()]), "Someone changed that piece, so I left it."], True),
}


@pytest.mark.parametrize("answered", list(ONE_TRY))
async def test_a_question_back_or_a_refused_edit_is_not_asked_again_and_the_reply_is_kept(
    writing: Writing, answered: str
) -> None:
    chat, files, model, _ = writing
    answers, files.refuses = ONE_TRY[answered]
    model.answers += answers
    assert await _send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]) == "done"
    assert (model.tries(), len(model.turns)) == (1, len(answers)), f"the model was asked {len(model.turns)} times"
    assert files.edits == []
    reply = await _reply(chat)
    assert (reply["content"].strip(), reply.get("documentUnchanged")) == (answers[-1], True), reply


async def test_a_message_with_no_part_chosen_answered_with_text_is_not_asked_again(writing: Writing) -> None:
    chat, files, model, _ = writing
    model.answers += [DONE]
    assert await _send(chat, ASK, openDocument=DOC) == "done"
    assert len(model.turns) == 1, f"the model was asked {len(model.turns)} times"
    assert files.edits == []
    reply = await _reply(chat)
    assert (reply["content"].strip(), reply.get("documentUnchanged")) == (DONE, None), reply


async def test_stop_pressed_during_the_second_try_ends_the_turn_stopped_and_runs_no_edit(
    writing: Writing, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, files, model, _ = writing
    model.answers += [DONE, Reply(tool_calls=[_edit()]), "It reads 14% now."]
    asked, release = asyncio.Event(), asyncio.Event()

    async def held(messages: list[Json], tools: list[Json]) -> Answer:
        answer = model.script(messages, tools)
        if len(model.turns) == 2 and not asked.is_set():
            # The second try: held with its edit unanswered until Stop is pressed.
            asked.set()
            await release.wait()
        return answer

    monkeypatch.setattr(conftest, "scripted", held)
    sending = asyncio.create_task(_send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]))
    waiting = asyncio.create_task(asked.wait())
    await asyncio.wait({sending, waiting}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
    waiting.cancel()
    assert asked.is_set(), "the turn ended without a second try"
    runs = ok(await chat.client.get(f"/v1/threads/{chat.thread}/runs", headers=chat.who))
    (run,) = [r["runId"] for r in runs if r["status"] == "running"]
    stop = await chat.client.post(f"/v1/threads/{chat.thread}/runs/{run}/cancel", headers=chat.who)
    assert stop.status_code == 200, stop.text
    release.set()
    await asyncio.wait_for(sending, 60)
    assert files.edits == [], "the stopped turn still changed the document"
    reply = await _reply(chat)
    assert (model.tries(), reply.get("stopped")) == (2, True)
    assert (reply["content"], reply.get("documentUnchanged")) == (DONE, True), reply


# Half an answer: words, then a call, so the next request is where the second try fails.
HALF = Reply("Let me look first.", [ToolCall(VIEW, {"id": DOC})])

# How the second try ends badly: the answers after the first one, the agent's step limit, what stops a request that
# never answers, how the stream ends.
BAD_ENDS: dict[str, tuple[Sequence[Answer], int | None, str | None, str]] = {
    "the provider fails": ([Reply(status=500)], None, None, "error"),
    "the budget is spent": ([Reply(status=429, error={"error": {"code": "budget_reached"}})], None, None, "done"),
    "the steps run out": ([Reply("Let me look first.", [ToolCall(VIEW, {"id": DOC})])] * 2, 3, None, "done"),
    "a call is refused after half an answer": ([HALF, Reply(status=500)], None, None, "error"),
    "the time runs out after half an answer": ([HALF], None, "time", "error"),
    "Stop is pressed after half an answer": ([HALF, Reply(tool_calls=[_edit()])], None, "stop", "done"),
}


@pytest.mark.parametrize("ending", list(BAD_ENDS))
async def test_a_second_try_that_ends_badly_leaves_the_first_answer_in_the_reply(
    writing: Writing, ending: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, _, model, app = writing
    answers, steps, hangs, ends = BAD_ENDS[ending]
    if steps:
        _max_steps(app, steps)
    model.answers += [DONE, *answers]
    asked, release = asyncio.Event(), asyncio.Event()

    async def held(messages: list[Json], tools: list[Json]) -> Answer:
        answer = model.script(messages, tools)
        # The request after the half answer never answers.
        if hangs and len(model.turns) == 3:
            asked.set()
            await release.wait()
        return answer

    monkeypatch.setattr(conftest, "scripted", held)
    if hangs == "time":
        monkeypatch.setattr(turn_requests, "TurnRequest", partial(TurnRequest, deadline_seconds=8))
    sending = asyncio.create_task(_send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]))
    if hangs == "stop":
        await asyncio.wait_for(asked.wait(), 30)
        runs = ok(await chat.client.get(f"/v1/threads/{chat.thread}/runs", headers=chat.who))
        (run,) = [r["runId"] for r in runs if r["status"] == "running"]
        stopped = await chat.client.post(f"/v1/threads/{chat.thread}/runs/{run}/cancel", headers=chat.who)
        assert stopped.status_code == 200, stopped.text
        release.set()
    assert await asyncio.wait_for(sending, 60) == ends
    release.set()
    reply = await _reply(chat)
    # The first answer as it was: no half of another one after it, and it is not called cut short.
    assert (reply["content"], reply.get("documentUnchanged")) == (DONE, True), reply


# Who makes the edit, and whether the time runs out while it is still being saved.
EDITS: dict[str, tuple[bool, bool]] = {
    "a helper's edit": (True, False),
    "a helper's edit still being saved when the time runs out": (True, True),
    "the reply's own edit still being saved when the time runs out": (False, True),
}


@pytest.mark.parametrize("edit", list(EDITS))
async def test_an_edit_saved_or_still_being_saved_is_not_marked_as_leaving_the_document_unchanged(
    writing: Writing, edit: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, files, model, app = writing
    helped, held = EDITS[edit]
    files.holds_edits = held
    if held:
        monkeypatch.setattr(turn_requests, "TurnRequest", partial(TurnRequest, deadline_seconds=8))
    answers: list[Answer] = [Reply(tool_calls=[_edit()])]
    if helped:
        agents = app.state.runtime.catalog.agents
        at = next(i for i, a in enumerate(agents) if a.id != acting.AGENT and app.state.runtime.catalog.agent(a.id))
        helper = agents[at].id
        agents[at] = agents[at].model_copy(update={"tools": [VIEW, EDIT]})
        _change_agent(app, tools=[*app.state.runtime.catalog.agent(acting.AGENT).tools, f"agent:{helper}"])
        ask = Reply(tool_calls=[ToolCall(f"agent__{helper}", {"question": ASK})])
        answers = [ask, *answers, "Rewritten.", "It is rewritten.", "It reads 14% now."]
    model.answers += answers
    assert await asyncio.wait_for(_send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]), 60) == (
        "error" if held else "done"
    )
    assert len(files.edits) == (0 if held else 1), (files.edits, model.turns[-1][-2:])
    reply = await _reply(chat)
    assert reply.get("documentUnchanged") is None, reply


async def test_a_workflow_that_has_not_ended_leaves_the_reply_unmarked(
    writing: Writing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its call answers as worked while the run goes on, and what the run does next may change the document."""
    chat, _, model, app = writing
    await publish(app.state.runtime, flow("slow_report", wait(seconds=600), {"out": "done"}))
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)
    held = app.state.runtime.catalog.agent(acting.AGENT).tools
    _change_agent(app, tools=[*held, "workflow:slow_report"])
    plan = Reply(tool_calls=[ToolCall("plan", conftest.SCRIPTED_PLAN)])
    start = Reply(tool_calls=[ToolCall("workflow__slow_report", {})])
    model.answers += [plan, start, "It is running."]
    assert await _send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]) == "done"
    reply = await _reply(chat)
    [run] = [c for c in reply["toolCalls"] if c["name"] == "workflow__slow_report"]
    assert (run["status"], run["output"]["status"]) == ("success", "queued"), run
    assert reply.get("documentUnchanged") is None, reply


# What happens beside the open document, and whether the reply then says it is unchanged.
BESIDE: dict[str, tuple[str, bool | None]] = {
    "another document is edited": ("", True),
    "the open document can no longer be read": ("lost", None),
    "the second read comes back broken": ("broken", None),
    "the open document could never be read": ("unread", None),
}


@pytest.mark.parametrize("beside", list(BESIDE))
async def test_the_mark_goes_by_the_open_document_and_is_left_out_when_it_cannot_be_read(
    writing: Writing, beside: str
) -> None:
    chat, files, model, _ = writing
    how, unchanged = BESIDE[beside]
    files.texts[NOTE] = "Fees are 0.4%."
    files.loses_on_edit = DOC if how == "lost" else None
    files.breaks_reads = how == "broken"
    if how == "unread":
        del files.texts[DOC]
    other = ToolCall(EDIT, {**_edit().arguments, "id": NOTE})
    model.answers += [Reply(tool_calls=[other]), "I added it to the note."]
    assert await _send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]) == "done"
    assert [e["id"] for e in files.edits] == [NOTE], files.edits
    reply = await _reply(chat)
    assert (reply["content"], reply.get("documentUnchanged")) == ("I added it to the note.", unchanged), reply


async def test_a_first_answer_on_the_last_step_is_not_asked_again(writing: Writing) -> None:
    chat, _, model, app = writing
    _max_steps(app, 2)
    model.answers += [DONE, "I still cannot."]
    assert await _send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]) == "done"
    reply = await _reply(chat)
    assert (model.tries(), reply["content"], reply.get("documentUnchanged")) == (1, DONE, True), reply


async def test_a_guarded_agents_first_answer_is_not_left_unchecked_when_the_second_try_fails(writing: Writing) -> None:
    chat, _, model, app = writing
    rule = GuardrailRule(guardrailId="gr_tips", version=1, name="No tips", topics=["stock tips"], message="No tips.")
    _change_agent(app, guardrails=[rule])
    model.answers += [DONE, Reply("Let me look.", [ToolCall(VIEW, {"id": DOC})]), Reply(status=500)]
    assert await _send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]) == "error"
    assert model.tries() == 2, f"the model was asked {model.tries()} times"
    reply = await _reply(chat)
    assert (reply["content"], reply.get("documentUnchanged")) == ("", True), reply


# The writes that wait, what a reviewer decides of each, and whether the reply then says the document is unchanged.
DECIDED: dict[str, tuple[list[str], list[str], bool | None]] = {
    "approved": ([EDIT], ["approved"], None),
    "rejected": ([EDIT], ["rejected"], True),
    "one approved, then one rejected, then another app's": (
        [EDIT, EDIT, OTHER],
        ["approved", "rejected", "approved"],
        None,
    ),
    "another app's write approved": ([OTHER], ["approved"], True),
}


@pytest.mark.parametrize("decided", list(DECIDED))
async def test_after_a_review_the_reply_is_marked_only_when_no_edit_ran_and_is_not_asked_again(
    writing: Writing, decided: str
) -> None:
    chat, files, model, app = writing
    writes, decisions, unchanged = DECIDED[decided]
    files.gated = True
    _change_agent(app, tools=[*app.state.runtime.catalog.agent(acting.AGENT).tools, OTHER])
    calls = [
        _edit(f"Cash is {14 + n}% of the portfolio.") if tool == EDIT else ToolCall(tool, {"reason": "Moved"})
        for n, tool in enumerate(writes)
    ]
    plan = Reply(tool_calls=[ToolCall("plan", conftest.SCRIPTED_PLAN)])
    model.answers += [plan, *(Reply(tool_calls=[c]) for c in calls), "I have finished."]
    assert await _send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]) == "done"
    waiting = await _reply(chat)
    assert waiting.get("documentUnchanged") is None, waiting
    for decision in decisions:
        url = f"/reviews/{chat.thread}/decision"
        res = await chat.client.post(url, json={"decision": decision}, headers=acting.REVIEWER)
        assert res.status_code == 200, res.text
    assert len(files.edits) == [*zip(writes, decisions, strict=True)].count((EDIT, "approved")), files.edits
    assert len(model.turns) == len(decisions) + 2, f"the model was asked {len(model.turns)} times"
    reply = await _reply(chat)
    assert reply.get("documentUnchanged") is unchanged, reply


async def test_an_agent_that_no_longer_holds_the_tool_is_not_shown_its_earlier_calls(writing: Writing) -> None:
    chat, _, model, app = writing
    model.answers += [Reply(tool_calls=[_edit()]), "Done."]
    assert await _send(chat, "Make this shorter.", openDocument=DOC) == "done"
    held = app.state.runtime.catalog.agent(acting.AGENT).tools
    _change_agent(app, tools=[t for t in held if t != EDIT])
    assert await _send(chat, "What does it say now?") == "done"
    sent = next(m for m in reversed(model.calls) if "What does it say now?" in json.dumps(m))
    assert calls_in(sent) == [], calls_in(sent)


def _stored(server: str, name: str, given: dict[str, Any]) -> StoredCall:
    saved: Json = {"id": DOC, "revision": 4}
    return StoredCall(id="c1", name=name, server=server, input=given, output=saved, status="success", duration_ms=1)


def _said(*calls: StoredCall) -> Json:
    return history_entry(ChatMessage(id="m1", role="assistant", content="Done.", at="t", tool_calls=list(calls)))


def test_a_teams_own_tool_named_as_a_built_in_one_is_kept_as_a_read() -> None:
    entry = _said(_stored("Ledger", "create_document", {"title": "Invoice 7"}))
    [kept] = cast(list[Json], entry["calls"])
    assert "wroteDocument" not in kept and "Invoice 7" in str(kept["input"]), entry


async def test_the_edits_sent_again_are_capped_in_total_and_the_newest_are_the_ones_sent_whole(
    writing: Writing,
) -> None:
    chat, _, model, _ = writing
    edits = [_edit(f"{n} " + "x" * 3_700) for n in range(4)]
    model.answers += [Reply(tool_calls=edits), "Done."]
    assert await _send(chat, "Make these longer.", openDocument=DOC) == "done"
    assert await _send(chat, "What does it say now?") == "done"
    sent = [given for _, given in calls_in(model.turns[-1])]
    assert ["ops" in given for given in sent] == [False, True, True, True], [sorted(g) for g in sent]


async def test_the_published_run_route_ends_on_a_message_that_says_the_document_is_unchanged(writing: Writing) -> None:
    chat, _, model, _ = writing
    model.answers += [DONE, "Done, it is rewritten."]
    message = {"content": ASK, "openDocument": DOC, "selection": PARTS["pieces"]}
    url = f"/v1/threads/{chat.thread}/runs/stream"
    res = await chat.client.post(url, json={"message": message}, headers=chat.who)
    assert res.status_code == 200, res.text[:200]
    [done] = [e for e in sse_events(res.text) if "done" in str(e.get("type") or e.get("event"))]
    assert '"documentUnchanged": true' in json.dumps(done), done


async def test_a_choice_whose_revision_would_not_be_checked_is_refused(writing: Writing) -> None:
    chat, _, _, _ = writing
    message = {"content": ASK, "openDocument": DOC, "selection": {**PARTS["pieces"], "revision": 3}}
    url = f"/v1/threads/{chat.thread}/runs/stream"
    refused = await chat.client.post(url, json={"message": message}, headers=chat.who)
    assert (refused.status_code, refused.json()["error"]["code"]) == (503, "unavailable"), refused.text


HELD: dict[str, Json] = {
    "pieces": {"documentId": DOC, "pieces": ["pc_cash"]},
    "after": {"documentId": DOC, "after": "pc_cash"},
}


@pytest.mark.parametrize("closed", [[NOTE], [NOTE, DOC]], ids=["one of two", "both"])
async def test_a_reply_that_goes_on_after_a_review_works_from_current_documents(
    writing: Writing, closed: list[str]
) -> None:
    chat, files, model, _ = writing
    files.texts[NOTE] = "Fees are 0.4%."
    assert await _send(chat, "Have a look.", openDocument=NOTE) == "done"
    files.gated = True
    model.answers += [Reply(tool_calls=[ToolCall("plan", conftest.SCRIPTED_PLAN)]), Reply(tool_calls=[_edit()])]
    assert await _send(chat, ASK, openDocument=DOC) == "done"
    before, asked = json.dumps(model.turns[-1]), len(model.turns)
    assert "Cash is 12%" in before and "Fees are 0.4%" in before, before
    # While the edit waits the person types in one, and some may not be read any more.
    files.texts[DOC] = "Cash is 13%, as typed."
    for document in closed:
        del files.texts[document]
    url, earlier = f"/reviews/{chat.thread}/decision", len(files.seen)
    res = await chat.client.post(url, json={"decision": "approved"}, headers=acting.REVIEWER)
    assert res.status_code == 200, res.text
    assert (len(files.edits), len(model.turns)) == (1, asked + 1), "the reply did not go on once with its edit"
    readers = {who for what, who in files.seen[earlier:] if what.startswith("read ")}
    assert readers == {who for what, who in files.seen[:earlier] if what.startswith("read ")}, "read as the asker"
    after = json.dumps(model.turns[-1])
    assert "Cash is 12%" not in after and "Fees are 0.4%" not in after, after
    readable = DOC not in closed
    assert ("Cash is 13%" in after, "<items>" in after) == (readable, readable), after
    assert ASK in after, "the person's own words stay"


@pytest.mark.parametrize("part", list(HELD))
async def test_an_edit_approved_later_is_still_held_to_the_part_the_message_chose(writing: Writing, part: str) -> None:
    chat, files, model, _ = writing
    files.gated = True
    model.answers += [Reply(tool_calls=[ToolCall("plan", conftest.SCRIPTED_PLAN)]), Reply(tool_calls=[_edit()])]
    model.answers += ["I have finished."]
    assert await _send(chat, ASK, openDocument=DOC, selection=PARTS[part]) == "done"
    assert files.edits == []
    url = f"/reviews/{chat.thread}/decision"
    res = await chat.client.post(url, json={"decision": "approved"}, headers=acting.REVIEWER)
    assert res.status_code == 200, res.text
    assert files.limits == [HELD[part]], files.limits
    # The next message chose nothing, so its edit is held to nothing.
    files.gated = False
    model.answers += [Reply(tool_calls=[_edit()]), "Done."]
    assert await _send(chat, "Now the whole of it.", openDocument=DOC) == "done"
    assert (files.limits[-1], files.strays) == (None, []), (files.limits, files.strays)


async def test_a_helper_asked_to_edit_is_held_to_the_part_the_message_chose(writing: Writing) -> None:
    chat, files, model, app = writing
    acting._grant(app, "agent:ag_branch")  # pyright: ignore[reportPrivateUsage]
    agents = app.state.runtime.catalog.agents
    at = next(i for i, a in enumerate(agents) if a.id == "ag_branch")
    agents[at] = agents[at].model_copy(update={"tools": [*agents[at].tools, VIEW, EDIT]})
    asks = ToolCall("agent__ag_branch", {"question": "Rewrite the paragraph on cash."})
    model.answers += [Reply(tool_calls=[asks]), Reply(tool_calls=[_edit()]), "Done.", "Done."]
    assert await _send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]) == "done"
    assert files.limits == [HELD["pieces"]], (files.limits, model.turns[-1])


async def test_a_reply_whose_edit_was_refused_as_outside_says_why_nothing_changed(writing: Writing) -> None:
    chat, files, model, _ = writing
    files.refuses, files.refused_as = True, "outside_choice"
    model.answers += [Reply(tool_calls=[_edit()]), "Only that paragraph may change, so I left it."]
    end = await _stream(chat, ASK, openDocument=DOC, selection=PARTS["pieces"])
    said = ("documentUnchanged", "documentUnchangedReason")
    assert [end["message"].get(k) for k in said] == [True, "outside_choice"], end
    reply = await _reply(chat)
    assert [reply.get(k) for k in said] == [True, "outside_choice"], reply
    # Any other refusal leaves the note as it was.
    files.refused_as = "stale_piece"
    model.answers += [Reply(tool_calls=[_edit()]), "Someone changed it, so I left it."]
    assert await _send(chat, ASK, openDocument=DOC, selection=PARTS["pieces"]) == "done"
    reply = await _reply(chat)
    assert [reply.get(k) for k in said] == [True, None], reply


@pytest.mark.parametrize("part", list(HELD))
async def test_a_reply_about_a_part_removed_meanwhile_says_the_part_is_gone(writing: Writing, part: str) -> None:
    chat, files, model, _ = writing
    said = ("documentUnchanged", "documentUnchangedReason")
    # The reply removes the part itself: that is a change it made, not a part that went missing.
    files.removes = {"pc_cash"}
    model.answers += [Reply(tool_calls=[_edit()]), "Taken out."]
    end = await _stream(chat, "Delete this.", openDocument=DOC, selection=PARTS[part])
    assert [end["message"].get(k) for k in said] == [None, None], end
    # Someone else removes it while the reply is made, and the save is refused.
    files.gone, files.refuses = set(), True
    model.answers += [Reply(tool_calls=[_edit()]), "Nothing was changed."]
    end = await _stream(chat, ASK, openDocument=DOC, selection=PARTS[part])
    assert [end["message"].get(k) for k in said] == [True, "chosen_part_gone"], end
    reply = await _reply(chat)
    assert [reply.get(k) for k in said] == [True, "chosen_part_gone"], reply
