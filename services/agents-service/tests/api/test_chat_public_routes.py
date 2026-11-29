"""A conversation on the documented thread routes, by failure mode: a person cannot change their own conversation
(the new chat.edit and chat.delete cells left unseeded); a teammate, or a Builder under the owner-only cap, changes
someone else's (a change cell checked without the chat.view read first); a hidden conversation comes back; a change
route acts on a thread that is not a conversation; a key still lists the chat's agents; a conversation started on
POST /v1/threads skips the chat's start."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.api.test_action_roles import KEY
from tests.api.test_action_roles import (
    stack as key_stack,  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
)
from tests.api.test_write_approval_policy import (
    dev_platform,  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
    person,
)

OWNER, TEAMMATE = person("usr_james", ["team_ops"], role="viewer"), person("usr_maya", ["team_ops"], role="viewer")


async def _start(client: AsyncClient, who: dict[str, str]) -> str:
    made = await client.post("/v1/threads", json={"chat": {"agentId": "ag_dispute", "kbIds": []}}, headers=who)
    assert made.status_code == 201, made.text
    return str(made.json()["data"]["id"])


async def _changes(client: AsyncClient, tid: str, who: dict[str, str]) -> dict[str, int]:
    """The status of every conversation change route, as `who`."""
    at = f"/v1/threads/{tid}"
    calls: dict[str, Any] = {
        "rename": client.patch(at, json={"title": "Dispute C-1042"}, headers=who),
        "pin": client.patch(at, json={"pinned": True}, headers=who),
        "rate": client.patch(f"{at}/messages/m_none", json={"feedback": {"rating": "up"}}, headers=who),
        "settings": client.patch(f"{at}/settings", json={}, headers=who),
        "connectors": client.put(f"{at}/connectors", json={"off": []}, headers=who),
        "settings_get": client.get(f"{at}/settings", headers=who),
    }
    return {name: (await call).status_code for name, call in calls.items()}


async def test_a_person_changes_and_hides_their_own_conversation(dev_platform: AsyncClient) -> None:  # noqa: F811
    for who in (OWNER, person("usr_ana", ["team_ops"], role="chat_user")):
        tid = await _start(dev_platform, who)
        got = await _changes(dev_platform, tid, who)
        # A rating names a message the conversation holds; m_none is not one of them.
        assert got == {"rename": 200, "pin": 200, "rate": 404, "settings": 200, "connectors": 200, "settings_get": 200}
        listed = await dev_platform.get("/v1/threads", params={"conversation": "true"}, headers=who)
        assert tid in [t["id"] for t in listed.json()["data"]["data"]], listed.text
        assert (await dev_platform.delete(f"/v1/threads/{tid}", headers=who)).status_code == 200
        assert (await dev_platform.get(f"/v1/threads/{tid}", headers=who)).status_code == 404
        listed = await dev_platform.get("/v1/threads", params={"conversation": "true"}, headers=who)
        assert tid not in [t["id"] for t in listed.json()["data"]["data"]]


async def test_nobody_else_reads_or_changes_a_conversation(dev_platform: AsyncClient) -> None:  # noqa: F811
    tid = await _start(dev_platform, OWNER)
    # A Builder holds chat.edit and chat.delete at all; the owner-only cap keeps its chat.view read at its own.
    for who in (TEAMMATE, person("usr_lee", ["team_ops"], role="builder")):
        sealed = await dev_platform.get(f"/v1/threads/{tid}", headers=who)
        assert sealed.status_code == 200 and sealed.json()["data"] == {"id": tid, "readable": False}, sealed.text
        assert set((await _changes(dev_platform, tid, who)).values()) == {404}
        assert (await dev_platform.delete(f"/v1/threads/{tid}", headers=who)).status_code == 404
        for route, body in (
            ("bulk-update", {"ids": [tid], "patch": {"pinned": True}}),
            ("bulk-delete", {"ids": [tid]}),
        ):
            done = await dev_platform.post(f"/v1/threads/{route}", json=body, headers=who)
            assert done.status_code == 200 and done.json()["data"]["updated"] == [], done.text
    assert (await dev_platform.get(f"/v1/threads/{tid}", headers=OWNER)).json()["data"]["title"] != "Dispute C-1042"


async def test_a_thread_that_is_not_a_conversation_is_not_changed(
    key_stack: tuple[AsyncClient, AsyncEngine],  # noqa: F811
) -> None:
    client, _ = key_stack
    made = await client.post("/v1/threads", json={"graph": "dispute_email"}, headers=KEY)
    assert made.status_code == 201, made.text
    tid = made.json()["data"]["threadId"]
    assert (await client.get(f"/v1/threads/{tid}", headers=KEY)).json()["data"]["threadId"] == tid
    assert (await client.patch(f"/v1/threads/{tid}", json={"title": "x"}, headers=KEY)).status_code == 404
    assert (await client.delete(f"/v1/threads/{tid}", headers=KEY)).status_code == 404


async def test_a_key_is_refused_the_chat_pickers_and_still_lists_agents(
    key_stack: tuple[AsyncClient, AsyncEngine],  # noqa: F811
) -> None:
    client, _ = key_stack
    for path in ("/v1/chat-targets", "/v1/chat-targets/options", "/v1/default-agent"):
        assert (await client.get(path, headers=KEY)).status_code == 403, path
    assert (await client.get("/v1/agents", headers=KEY)).status_code == 200


async def test_a_conversation_starts_on_the_thread_route_with_one_start(dev_platform: AsyncClient) -> None:  # noqa: F811
    tid = await _start(dev_platform, OWNER)
    read = (await dev_platform.get(f"/v1/threads/{tid}", headers=OWNER)).json()["data"]
    assert (read["agentId"], read["messages"]) == ("ag_dispute", []), read
    both: dict[str, object] = {"graph": "dispute_email", "chat": {"agentId": "ag_dispute", "kbIds": []}}
    none: dict[str, object] = {}
    for body in (both, none):
        assert (await dev_platform.post("/v1/threads", json=body, headers=OWNER)).status_code == 400
