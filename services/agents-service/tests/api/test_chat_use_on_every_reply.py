"""chat.run on every way a reply starts (ops_access, the chat area): a person whose role an admin took the chat run cell
off still reads their conversations, but cannot make the agent reply in one, by any route.
An answer to the agent's question only records the form; the console sends it as the next message, checked here."""

from __future__ import annotations

import pytest

from tests.api.test_chat_retry import (
    STREAM,
    VIEWER,
    VIEWER_WITHOUT_CHAT_RUN,
    Stack,
    _ask,  # pyright: ignore[reportPrivateUsage]
    _messages,  # pyright: ignore[reportPrivateUsage]
    signed_in,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.api.test_team_default_agent import move
from tests.engine.test_lifecycle_rights import person

# A builder whose role an admin took the chat run cell off: still tests the team's agents (agents.edit).
BUILDER_WITHOUT_CHAT_RUN = person("james", "team_ops", "builder", unticked=(("chat", "run"),))

# The route a reply starts from, and the body that starts it.
ROUTES = {
    "send": ("/v1/chat/threads/{t}/messages", {"content": "And for a joint account?"}),
    "regenerate": ("/v1/chat/threads/{t}/messages", {"content": ""}),
    "thread_run": ("/v1/threads/{t}/runs/stream", {"message": {"content": "And for a joint account?"}}),
}


@pytest.mark.parametrize("route", list(ROUTES))
async def test_a_person_without_chat_run_cannot_start_a_reply_in_their_own_conversation(
    signed_in: Stack,  # noqa: F811
    route: str,
) -> None:
    # Only starting a conversation checked chat.run, so a person stopped from chatting could still make the agent
    # answer, and pay for it, in any conversation they already had.
    client, _, models = signed_in
    thread = await _ask(client, VIEWER)
    reply = (await _messages(client, thread, VIEWER))[-1]["id"]
    path, body = ROUTES[route]
    if route == "regenerate":
        body = {**body, "regenerate": reply}
    paid = len(models.reply_calls())
    refused = await client.post(path.format(t=thread), json=body, headers={**VIEWER_WITHOUT_CHAT_RUN, **STREAM})
    assert refused.status_code == 403, refused.text
    assert len(models.reply_calls()) == paid, "a refused reply ran the model"
    shown = await _messages(client, thread, VIEWER_WITHOUT_CHAT_RUN)
    assert shown[-1]["id"] == reply, "a refused reply changed the conversation"


async def test_a_person_without_chat_run_cannot_stop_a_reply_in_their_own_conversation(
    signed_in: Stack,  # noqa: F811
) -> None:
    # The reply check runs before the run's state is read, so an ended run answers 403 here and 409 run_finished
    # only for a person who may stop it.
    client, _, _ = signed_in
    thread = await _ask(client, VIEWER)
    runs = await client.get(f"/v1/threads/{thread}/runs", headers=VIEWER_WITHOUT_CHAT_RUN)
    assert runs.status_code == 200, runs.text
    run_id = runs.json()["data"][-1]["runId"]
    refused = await client.post(f"/v1/threads/{thread}/runs/{run_id}/cancel", headers=VIEWER_WITHOUT_CHAT_RUN)
    assert refused.status_code == 403, refused.text
    allowed = await client.post(f"/v1/threads/{thread}/runs/{run_id}/cancel", headers=VIEWER)
    assert allowed.status_code == 409 and allowed.json()["error"]["code"] == "run_finished", allowed.text


async def test_a_builder_without_chat_run_still_gets_replies_in_their_test_of_an_agent(
    signed_in: Stack,  # noqa: F811
) -> None:
    # A test conversation is the builder's check of a draft and is guarded by agents.edit on every turn; asking it for
    # chat.run as well would stop a builder from testing the agent they are changing.
    client, _, models = signed_in
    made = await client.post(
        "/v1/chat/threads",
        json={"agentId": "ag_fraud", "kbIds": [], "test": True},
        headers=BUILDER_WITHOUT_CHAT_RUN,
    )
    assert made.status_code == 201, made.text
    thread = str(made.json()["data"]["id"])
    paid = len(models.reply_calls())
    sent = await client.post(
        f"/v1/chat/threads/{thread}/messages",
        json={"content": "And for a joint account?"},
        headers={**BUILDER_WITHOUT_CHAT_RUN, **STREAM},
    )
    assert sent.status_code == 200, sent.text
    assert len(models.reply_calls()) > paid, "the test conversation's reply never ran the model"
    assert (await _messages(client, thread, BUILDER_WITHOUT_CHAT_RUN))[-1]["role"] == "assistant"


async def test_a_reply_is_checked_in_the_agents_team_when_the_agent_moved_to_another_team_after_the_conversation_began(
    signed_in: Stack,  # noqa: F811
) -> None:
    # The conversation stays in the team it started in, but chat.run is the agent's team's to give: reading it from the
    # conversation's team would let a team that no longer owns the agent keep running it.
    client, rt, models = signed_in
    thread = await _ask(client, VIEWER)
    reply = (await _messages(client, thread, VIEWER))[-1]["id"]
    await move(rt, "ag_fraud", "team_fraud")
    paid = len(models.reply_calls())
    refused = await client.post(
        f"/v1/chat/threads/{thread}/messages",
        json={"content": "And for a joint account?"},
        headers={**VIEWER, **STREAM},
    )
    assert refused.status_code == 403, refused.text
    error = refused.json()["error"]
    assert (error["code"], error["details"]["teamId"]) == ("team_forbidden", "team_fraud"), refused.text
    assert len(models.reply_calls()) == paid, "a refused reply ran the model"
    assert (await _messages(client, thread, VIEWER))[-1]["id"] == reply, "a refused reply changed the conversation"
