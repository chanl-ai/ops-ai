"""An agent asks which document or part a message meant, by failure mode: the model is called again after asking or
the question is shown twice; the next message does not say what was asked; a choice names a document that is not in
this chat, one the person may no longer read, or a part that is not there; and an edit made in the same step as the
question is saved, or made by a helper asked in that step.

The model is scripted at its HTTP edge and tools-service is faked at its own; every test goes through the send route."""

from __future__ import annotations

import json
from typing import Any

import pytest

from ops_agent_kernel.testing import Reply, ToolCall
from ops_agents.api import child_runs
from tests import conftest
from tests.conftest import returned, sse_events
from tests.engine.test_wait_and_reminders import flow, wait

from . import test_chat_edits_the_document as edits
from . import test_whom_a_tool_call_acts_for as acting
from .test_chat_edits_the_document import DOC, NOTE, Writing
from .test_engine_workflow_tool import publish

writing = edits.writing
# The edit tests' own helpers: an edit of the review, the last reply as a reload shows it, and one message sent.
_edit, _reply = edits._edit, edits._reply  # pyright: ignore[reportPrivateUsage]
_send = edits._send  # pyright: ignore[reportPrivateUsage]

WHICH = "ask_which_one"
ASKED = "Which should be shorter?"
NOTE_TEXT = "Fees were waived in March."
OF_REVIEW = {"documentId": DOC, "pieceId": f"p_{DOC}"}
OF_NOTE = {"documentId": NOTE, "pieceId": f"p_{NOTE}"}


def _which(*choices: dict[str, str]) -> ToolCall:
    return ToolCall(WHICH, {"question": ASKED, "choices": [{**c} for c in choices]})


class _ReadOnce(dict[str, str]):
    """The shelf's texts where the note reads once more and is then gone: the turn's opening read has it, a read made
    later in the same turn does not."""

    def get(self, key: str, default: Any = None) -> Any:
        return self.pop(key, default) if key == NOTE else super().get(key, default)


async def _events(writing: Writing, text: str, **fields: Any) -> list[dict[str, Any]]:
    chat = writing[0]
    headers = {**chat.who, "Accept": "text/event-stream"}
    path = f"/chat/threads/{chat.thread}/messages"
    res = await chat.client.post(path, json={"content": text, **fields}, headers=headers)
    assert res.status_code == 200, res.text[:200]
    return [dict(e) for e in sse_events(res.text)]


async def _two_documents(writing: Writing) -> None:
    """A chat that is about the note and the review."""
    chat, files, _, _ = writing
    files.texts[NOTE] = NOTE_TEXT
    assert await _send(chat, "Read this.", openDocument=NOTE) == "done"


async def test_the_question_ends_the_reply_once_and_the_next_message_says_what_was_asked(writing: Writing) -> None:
    chat, files, model, _ = writing
    await _two_documents(writing)
    model.turns.clear()
    model.answers += [Reply(tool_calls=[_which(OF_REVIEW, OF_NOTE)])]
    events = await _events(writing, "Make it shorter.", openDocument=DOC)
    assert events[-1]["type"] == "done", events[-1]
    assert len(model.turns) == 1, f"the model was called {len(model.turns)} times"
    asked = [e for e in events if e["type"] == "question"]
    assert [e["text"] for e in asked] == [ASKED], events
    reply = await _reply(chat)
    question = reply["question"]
    assert (question["text"], question.get("answer")) == (ASKED, None), question
    choices = question["choices"]
    assert [(c["documentId"], c["pieceId"]) for c in choices] == [(DOC, f"p_{DOC}"), (NOTE, f"p_{NOTE}")], choices
    assert len({c["id"] for c in choices}) == 2
    # Named from what the documents read as now, not from anything the model wrote.
    assert "Cash is 12%" in choices[0]["label"] and NOTE_TEXT in choices[1]["label"], choices
    assert not reply.get("widgets") and files.edits == [], reply
    model.answers += ["Shortened."]
    assert await _send(chat, "The note.") == "done"
    sent = json.dumps(model.turns[-1])
    assert ASKED in sent and f"2) {NOTE} part p_{NOTE}" in sent, sent


async def test_a_choice_that_is_not_the_persons_to_take_in_this_chat_is_never_shown(writing: Writing) -> None:
    chat, files, model, _ = writing
    await _two_documents(writing)
    # One the person may read that this chat is not about, and one of the chat's they may no longer read by the time
    # the question is asked.
    files.texts["file_other"] = "Another client's figures."
    files.texts = _ReadOnce(files.texts)
    model.answers += [
        Reply(tool_calls=[_which(OF_REVIEW, {"documentId": "file_other"})]),
        Reply(tool_calls=[_which(OF_REVIEW, {"documentId": NOTE})]),
        Reply(tool_calls=[_which(OF_REVIEW, {"documentId": DOC, "pieceId": "pc_gone"})]),
        "Which part do you mean?",
    ]
    events = await _events(writing, "Make it shorter.", openDocument=DOC)
    assert events[-1]["type"] == "done", events[-1]
    assert not [e for e in events if e["type"] == "question"], events
    said: list[dict[str, Any]] = [r for r in returned(model.turns[-1], every=True) if isinstance(r, dict)]
    assert len([r for r in said if "error" in r]) == 3, said
    reply = await _reply(chat)
    assert reply.get("question") is None and reply["content"].strip() == "Which part do you mean?", reply


async def test_an_edit_in_the_same_step_as_the_question_is_not_saved(writing: Writing) -> None:
    chat, files, model, _ = writing
    await _two_documents(writing)
    model.answers += [Reply(tool_calls=[_edit(), _which(OF_REVIEW, OF_NOTE)])]
    assert await _send(chat, "Make it shorter.", openDocument=DOC) == "done"
    assert files.edits == [], files.edits
    reply = await _reply(chat)
    assert reply["question"]["text"] == ASKED, reply


async def test_a_helper_asked_in_the_same_step_as_the_question_does_not_run(writing: Writing) -> None:
    chat, files, model, app = writing
    await _two_documents(writing)
    acting._grant(app, "agent:ag_branch")  # pyright: ignore[reportPrivateUsage]
    agents = app.state.runtime.catalog.agents
    at = next(i for i, a in enumerate(agents) if a.id == "ag_branch")
    agents[at] = agents[at].model_copy(update={"tools": [*agents[at].tools, "view_document", "edit_document"]})
    helper = ToolCall("agent__ag_branch", {"question": "Make the paragraph on cash shorter."})
    model.answers += [Reply(tool_calls=[helper, _which(OF_REVIEW, OF_NOTE)]), Reply(tool_calls=[_edit()]), "Done."]
    assert await _send(chat, "Make it shorter.", openDocument=DOC) == "done"
    assert files.edits == [], files.edits
    reply = await _reply(chat)
    assert reply["question"]["text"] == ASKED, reply


async def test_a_workflow_called_in_the_same_step_as_the_question_does_not_start(
    writing: Writing, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat, files, model, app = writing
    await publish(app.state.runtime, flow("slow_report", wait(seconds=600), {"out": "done"}))
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)
    held = app.state.runtime.catalog.agent(acting.AGENT).tools
    edits._change_agent(app, tools=[*held, "workflow:slow_report"])  # pyright: ignore[reportPrivateUsage]
    await _two_documents(writing)
    plan = Reply(tool_calls=[ToolCall("plan", conftest.SCRIPTED_PLAN)])
    start = Reply(tool_calls=[ToolCall("workflow__slow_report", {}), _which(OF_REVIEW, OF_NOTE)])
    model.answers += [plan, start, "Done."]
    assert await _send(chat, "Make it shorter.", openDocument=DOC) == "done"
    reply = await _reply(chat)
    assert reply["question"]["text"] == ASKED and files.edits == [], reply
    [run] = [c for c in reply["toolCalls"] if c["name"] == "workflow__slow_report"]
    assert run["status"] != "success", run
