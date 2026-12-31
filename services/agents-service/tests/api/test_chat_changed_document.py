"""A reply that changed a document, by failure mode: it does not say so; it is written again by a regenerate, by an
edit of a message above it, by "Think harder" or by a retry, which applies the edit twice; and a reply that changed
nothing is held back with it.

The model is scripted at its HTTP edge and tools-service is faked at its own; every test goes through the public
routes."""

from __future__ import annotations

from typing import Any

from ops_agent_kernel.testing import Reply, ToolCall

from . import test_chat_edits_the_document as edits
from . import test_whom_a_tool_call_acts_for as acting
from .role_app import ok
from .test_chat_edits_the_document import DOC, Writing
from .test_chat_open_document import VIEW

writing = edits.writing
_edit, _send = edits._edit, edits._send  # pyright: ignore[reportPrivateUsage]


async def _messages(writing: Writing) -> list[dict[str, Any]]:
    chat = writing[0]
    return ok(await chat.client.get(f"/chat/threads/{chat.thread}", headers=chat.who))["messages"]


async def _changed(writing: Writing) -> list[dict[str, Any]]:
    """A chat with a reply that changed nothing, then one that edited the open document."""
    _, _, model, _ = writing
    model.answers += ["It is a review."]
    assert await _send(writing[0], "What is this?", openDocument=DOC) == "done"
    model.answers += [Reply(tool_calls=[_edit()]), "Reworded."]
    assert await _send(writing[0], "Reword the paragraph on cash.", openDocument=DOC) == "done"
    return await _messages(writing)


async def _post(writing: Writing, path: str, body: dict[str, Any]) -> tuple[int, str]:
    chat = writing[0]
    res = await chat.client.post(f"/chat/threads/{chat.thread}/{path}", json=body, headers=chat.who)
    return res.status_code, "" if res.status_code == 200 else str(res.json()["error"]["code"])


async def test_a_reply_that_changed_a_document_says_so_and_no_other_does(writing: Writing) -> None:
    shown = await _changed(writing)
    assert [m.get("documentChanged") for m in shown if m["role"] == "assistant"] == [None, True], shown


async def test_a_reply_that_changed_a_document_is_not_written_again(writing: Writing) -> None:
    _, files, model, _ = writing
    shown = await _changed(writing)
    model.answers += ["Never said."]
    above, reply = shown[0], shown[-1]
    for body in ({"content": "again", "regenerate": reply["id"]}, {"content": "What is it?", "edit": above["id"]}):
        assert await _post(writing, "messages", body) == (409, "changed_document"), body
    assert await _messages(writing) == shown
    assert model.answers == ["Never said."] and len(files.edits) == 1


async def test_a_reply_that_changed_nothing_is_still_written_again(writing: Writing) -> None:
    _, _, model, _ = writing
    model.answers += ["It is a review."]
    assert await _send(writing[0], "What is this?", openDocument=DOC) == "done"
    shown = await _messages(writing)
    model.answers += ["It is an annual review."]
    assert await _post(writing, "messages", {"content": "again", "regenerate": shown[-1]["id"]}) == (200, "")


async def test_think_harder_after_a_change_is_an_ordinary_message(writing: Writing) -> None:
    _, _, model, app = writing
    rt = app.state.runtime
    rt.settings = rt.settings.model_copy(update={"think_harder_alias": rt.settings.model_alias})
    shown = await _changed(writing)
    model.answers += ["Thought about it."]
    assert await _post(writing, "messages", {"content": "Think harder"}) == (200, "")
    after = await _messages(writing)
    assert after[: len(shown)] == shown and [m["role"] for m in after[len(shown) :]] == ["user", "assistant"], after


async def test_a_failed_reply_that_had_changed_a_document_is_not_retried(writing: Writing) -> None:
    _, files, model, _ = writing
    model.answers += [Reply(tool_calls=[_edit()]), Reply(status=429, error={"error": {"code": "rate_limited"}})]
    await _send(writing[0], "Reword the paragraph on cash.", openDocument=DOC)
    reply = (await _messages(writing))[-1]
    assert len(files.edits) == 1 and reply["role"] == "assistant", reply
    chat = writing[0]
    path = f"/v1/threads/{chat.thread}/messages/{reply['id']}/retry"
    res = await chat.client.post(path, json={}, headers=chat.who)
    assert (res.status_code, res.json()["error"]["code"]) == (409, "changed_document"), res.text[:300]


async def test_a_reply_whose_helper_changed_a_document_is_kept_as_its_own_would_be(writing: Writing) -> None:
    _, files, model, app = writing
    agents = app.state.runtime.catalog.agents
    at = next(i for i, a in enumerate(agents) if a.id != acting.AGENT and app.state.runtime.catalog.agent(a.id))
    helper = agents[at].id
    agents[at] = agents[at].model_copy(update={"tools": [VIEW, edits.EDIT]})
    held = app.state.runtime.catalog.agent(acting.AGENT).tools
    edits._change_agent(app, tools=[*held, f"agent:{helper}"])  # pyright: ignore[reportPrivateUsage]
    asks = Reply(tool_calls=[ToolCall(f"agent__{helper}", {"question": "Reword it."})])
    model.answers += [asks, Reply(tool_calls=[_edit()]), "Reworded.", "It is reworded."]
    assert await _send(writing[0], "Have it reworded.", openDocument=DOC) == "done"
    reply = (await _messages(writing))[-1]
    assert len(files.edits) == 1 and reply.get("documentChanged") is True, (files.edits, reply)
    body = {"content": "again", "regenerate": reply["id"]}
    assert await _post(writing, "messages", body) == (409, "changed_document")


async def test_a_reply_that_never_touched_a_document_does_not_wait_on_files(writing: Writing) -> None:
    _, files, model, _ = writing
    edited = (await _changed(writing))[-1]
    model.answers += ["It is a review."]
    assert await _send(writing[0], "What is it now?", openDocument=DOC) == "done"
    last = (await _messages(writing))[-1]
    files.unread = True
    again = {"content": "again", "regenerate": edited["id"]}
    assert (await _post(writing, "messages", again))[0] == 503, "a reply that changed one is not replaced unasked"
    model.answers += ["It is an annual review."]
    assert await _post(writing, "messages", {"content": "again", "regenerate": last["id"]}) == (200, "")
