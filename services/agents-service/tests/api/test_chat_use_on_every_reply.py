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
