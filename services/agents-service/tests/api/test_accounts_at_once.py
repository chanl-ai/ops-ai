"""Twenty teams of ten accounts chatting and reading their chat list at once, by failure mode: a list or a chat holds
another account's or team's rows while their requests overlap; a reply is written to another account's chat. The
accounts share their team ids and one person's address, so only the account and team a request acts for keep the rows
apart."""

from __future__ import annotations

import asyncio
import re

import pytest

from ops_agent_kernel.testing import last_user_text
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_policy import mint
from tests import conftest
from tests.api.test_registry_tenant_pins import PLATFORM, started, tenants
from tests.conftest import Answer, Json, sse_events

ACCOUNTS, TEAMS, READS = 10, ("team_ops", "team_risk"), 4
MARK = re.compile(r"mark-\d+-team_[a-z]+")


def names_its_chat(messages: list[Json], _tools: list[Json]) -> Answer:
    found = MARK.search(last_user_text(messages))
    return f"The answer for {found.group() if found else 'no chat'}."


def pat(tenant: str, team: str) -> dict[str, str]:
    claims = {
        "sub": "usr_pat",
        "email": "pat@example.test",
        "name": "Pat",
        "kind": "person",
        "security_team": "team_security",
        "aud": ["agents"],
        "tenant_id": tenant,
        "team_ids": [team],
        "roles": {team: "builder"},
    }
    return {"Authorization": f"Bearer {mint(claims, PLATFORM, ttl_s=TEST_TOKEN_TTL_S)}", "X-Team-Id": team}


async def test_accounts_chatting_and_listing_at_once_each_read_only_their_own(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(conftest, "scripted", names_its_chat)
    async with started(database_url, seed=False) as (client, _):
        chats: list[tuple[str, str, dict[str, str]]] = []
        for n in range(ACCOUNTS):
            tenant = tenants()[0]
            for team in TEAMS:
                me = pat(tenant, team)
                made = await client.post("/v1/chat/threads", json={"kbIds": []}, headers=me)
                assert made.status_code == 201, made.text
                chats.append((f"mark-{n}-{team}", str(made.json()["data"]["id"]), me))

        async def say(mark: str, chat: str, me: dict[str, str]) -> None:
            sent = await client.post(
                f"/v1/chat/threads/{chat}/messages",
                json={"content": f"Tell me about {mark}"},
                headers={**me, "Accept": "text/event-stream"},
            )
            assert sent.status_code == 200, (mark, sent.text)
            assert sse_events(sent.text)[-1]["type"] == "done", (mark, sent.text)
            assert set(MARK.findall(sent.text)) == {mark}, (mark, sent.text)

        async def read(mark: str, chat: str, me: dict[str, str]) -> None:
            for _ in range(READS):
                listed = await client.get("/v1/chat/threads", headers=me)
                assert listed.status_code == 200, listed.text
                ids = [row["id"] for row in listed.json()["data"]["data"]]
                assert ids == [chat], f"{mark} has {chat} and was listed {ids}"
                assert set(MARK.findall(listed.text)) <= {mark}, (mark, listed.text)

        acts = [act(*c) for c in chats for act in (say, read)]
        wrong = [w for w in await asyncio.gather(*acts, return_exceptions=True) if w is not None]
        assert not wrong, "\n".join(str(w)[:200] for w in wrong)
        for mark, chat, me in chats:
            reply = (await client.get(f"/v1/chat/threads/{chat}", headers=me)).json()["data"]["messages"][-1]
            assert (reply["role"], MARK.findall(reply["content"])) == ("assistant", [mark]), (mark, reply)
