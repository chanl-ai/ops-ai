"""The answer to "which one?", by failure mode: the choice does not limit the edit or is not kept with the question,
so a reload or a restarted service asks again; words typed instead are held to a part; a question is answered twice;
another person answers it; and a choice whose document was deleted or may no longer be read is taken anyway.

The model is scripted at its HTTP edge, tools-service is faked at its own and Files' read of a choice at the runtime;
every test goes through the send route."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import replace
from typing import Any

import httpx
import pytest

from ops_agent_kernel.testing import Reply, ToolCall
from ops_agents.store.graphs import GraphStore
from ops_service_kit.http import Json
from tests.engine.test_lifecycle_rights import BUILDER

from . import test_chat_edits_the_document as edits
from .role_app import ok
from .test_chat_edits_the_document import DOC, NOTE, Writing
from .test_chat_which_one import OF_NOTE, OF_REVIEW, _two_documents, _which  # pyright: ignore[reportPrivateUsage]

writing = edits.writing
_reply, _send = edits._reply, edits._send  # pyright: ignore[reportPrivateUsage]


async def _asked(writing: Writing) -> str:
    """A chat about two documents whose last reply asks which was meant; the question's id."""
    chat, _, model, _ = writing
    await _two_documents(writing)
    model.answers += [Reply(tool_calls=[_which(OF_REVIEW, OF_NOTE)])]
    assert await _send(chat, "Make it shorter.", openDocument=DOC) == "done"
    return str((await _reply(chat))["question"]["id"])


async def _answer(writing: Writing, question: str, who: dict[str, str] | None = None, **answer: str) -> httpx.Response:
    chat = writing[0]
    body: dict[str, Any] = {
        "content": answer.get("text") or "That one.",
        "openDocument": DOC,
        "answer": {"questionId": question, **answer},
    }
    return await chat.client.post(f"/chat/threads/{chat.thread}/messages", json=body, headers=who or chat.who)


async def _question(writing: Writing) -> dict[str, Any]:
    chat = writing[0]
    shown = ok(await chat.client.get(f"/chat/threads/{chat.thread}", headers=chat.who))["messages"]
    [question] = [m["question"] for m in shown if m.get("question")]
    return dict(question)


def _code(res: httpx.Response) -> tuple[int, str]:
    return res.status_code, res.json()["error"]["code"]


def _note_edit() -> ToolCall:
    reword: Json = {"op": "replace", "id": f"p_{NOTE}", "piece": {"kind": "text", "text": "Fees were waived."}}
    return ToolCall("edit_document", {"id": NOTE, "baseRevision": 3, "ops": [reword]})


async def test_a_choice_holds_the_edit_to_it_and_stays_answered(writing: Writing) -> None:
    _, files, model, _ = writing
    question = await _asked(writing)
    # The review was offered and not taken: the reply asks to edit it too.
    model.answers += [Reply(tool_calls=[_note_edit(), edits._edit()]), "Done."]  # pyright: ignore[reportPrivateUsage]
    res = await _answer(writing, question, choiceId="c2")
    assert res.status_code == 200, res.text[:200]
    limit = {"documentId": NOTE, "pieces": [f"p_{NOTE}"], "notDocuments": [DOC]}
    assert files.limits and all(sent == limit for sent in files.limits), files.limits
    # Read from the store, as after a restart.
    assert (await _question(writing))["answer"] == {"choiceId": "c2", "text": None}
    assert _code(await _answer(writing, question, choiceId="c1")) == (409, "already_answered")
    assert (await _question(writing))["answer"]["choiceId"] == "c2"
    assert len(model.answers) == 0


async def test_words_typed_instead_are_an_ordinary_message(writing: Writing) -> None:
    _, files, model, _ = writing
    question = await _asked(writing)
    model.answers += [Reply(tool_calls=[_note_edit()]), "Done."]
    res = await _answer(writing, question, text="Both of them.")
    assert res.status_code == 200, res.text[:200]
    assert files.limits == [None], files.limits
    assert (await _question(writing))["answer"] == {"choiceId": None, "text": "Both of them."}


async def test_only_the_person_asked_answers_and_only_their_own_question(writing: Writing) -> None:
    _, files, model, _ = writing
    question = await _asked(writing)
    model.answers += [Reply(tool_calls=[_note_edit()])]
    other = await _answer(writing, question, BUILDER, choiceId="c2")
    assert other.status_code in (403, 404), other.text[:200]
    assert (await _answer(writing, "q_none", choiceId="c2")).status_code == 404
    assert (await _answer(writing, question, choiceId="c9")).status_code == 422
    assert (await _question(writing)).get("answer") is None
    assert len(model.answers) == 1 and files.limits == [], files.limits


async def test_a_choice_that_is_gone_is_refused_and_shown_as_gone(writing: Writing) -> None:
    _, files, _, _ = writing
    question = await _asked(writing)
    del files.texts[NOTE]
    assert _code(await _answer(writing, question, choiceId="c2")) == (422, "choice_gone")
    shown = await _question(writing)
    assert shown.get("answer") is None, shown
    assert [c.get("unavailable") for c in shown["choices"]] == [None, "gone"], shown
    assert files.edits == []


async def test_a_choice_of_a_part_that_was_taken_out_is_gone(writing: Writing) -> None:
    _, files, model, _ = writing
    question = await _asked(writing)
    files.emptied.add(NOTE)
    files.seen.clear()
    model.answers += [Reply(tool_calls=[_note_edit()])]
    assert _code(await _answer(writing, question, choiceId="c2")) == (422, "choice_gone")
    assert len(model.answers) == 1 and files.limits == [], files.limits
    # Read for the person who answered, never for nobody.
    assert files.seen and files.seen[0][0] == f"read {NOTE}" and files.seen[0][1], files.seen


async def test_two_questions_whose_calls_have_one_id_are_each_answered_in_their_own_document(writing: Writing) -> None:
    """A model's call ids may repeat in one chat, so a question's id cannot be one."""
    chat, files, model, _ = writing
    await _two_documents(writing)
    which = replace(_which(OF_REVIEW, OF_NOTE), id="call_1")
    asked: list[str] = []
    for choice, edit in (("c2", _note_edit()), ("c1", edits._edit())):  # pyright: ignore[reportPrivateUsage]
        model.answers += [Reply(tool_calls=[which])]
        assert await _send(chat, "Make it shorter.", openDocument=DOC) == "done"
        asked.append(str((await _reply(chat))["question"]["id"]))
        model.answers += [Reply(tool_calls=[edit]), "Done."]
        res = await _answer(writing, asked[-1], choiceId=choice)
        assert res.status_code == 200, res.text[:200]
    assert len(set(asked)) == 2, asked
    assert [sent["documentId"] for sent in files.limits] == [NOTE, DOC], files.limits
    shown = ok(await chat.client.get(f"/chat/threads/{chat.thread}", headers=chat.who))["messages"]
    assert [m["question"]["answer"]["choiceId"] for m in shown if m.get("question")] == ["c2", "c1"], shown


async def test_a_second_choice_sent_while_the_first_is_taking_the_chat_is_not_taken(
    writing: Writing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two tabs, or a second try after a slow line: two edits from one question would look right and be wrong. The
    first holds the chat and is not yet recorded. The order is fixed here, as SQLite has one connection."""
    _, files, model, _ = writing
    question = await _asked(writing)
    holding, release, files.held_edit = asyncio.Event(), asyncio.Event(), asyncio.Event()
    finish = files.held_edit
    start_run, read_run = GraphStore.start_run, GraphStore.run
    second = ContextVar("second", default=False)

    async def held_start(store: GraphStore, *args: Any, **kwargs: Any) -> Any:
        holding.set()
        await release.wait()
        return await start_run(store, *args, **kwargs)

    async def read_once_the_first_waits(store: GraphStore, run_id: str) -> Any:
        if second.get():
            release.set()
            await files.reading.wait()
        return await read_run(store, run_id)

    monkeypatch.setattr(GraphStore, "start_run", held_start)
    monkeypatch.setattr(GraphStore, "run", read_once_the_first_waits)
    model.answers += [Reply(tool_calls=[_note_edit()]), "Done."]
    first = asyncio.create_task(_answer(writing, question, choiceId="c2"))
    await asyncio.wait_for(holding.wait(), 10)
    second.set(True)
    assert _code(await asyncio.wait_for(_answer(writing, question, choiceId="c1"), 20)) == (409, "already_answered")
    finish.set()
    assert (await first).status_code == 200
    assert [e["id"] for e in files.edits] == [NOTE], files.edits


async def test_a_second_choice_checked_before_the_first_was_stored_is_not_taken(writing: Writing) -> None:
    """The slow line: the second send found the question open, then the first ran to its end."""
    _, files, model, _ = writing
    question = await _asked(writing)
    release = asyncio.Event()
    files.held_read = (DOC, release)
    second = asyncio.create_task(_answer(writing, question, choiceId="c1"))
    await asyncio.wait_for(files.reading.wait(), 10)
    model.answers += [Reply(tool_calls=[_note_edit()]), "Done."]
    first = await _answer(writing, question, choiceId="c2")
    assert first.status_code == 200, first.text[:200]
    model.answers += [Reply(tool_calls=[edits._edit()]), "Done."]  # pyright: ignore[reportPrivateUsage]
    release.set()
    assert _code(await second) == (409, "already_answered")
    assert [e["id"] for e in files.edits] == [NOTE], files.edits
