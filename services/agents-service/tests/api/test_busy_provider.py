"""Twenty chats of five teams at once while the model provider refuses some calls as too many, by failure mode: a chat
is left with no answer and no reason; a team whose calls pass is told the model is busy because another team's are
refused; a reply reaches another chat; a refusal the provider lifts at once still ends the turn."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter

import httpx
import pytest

from ops_agent_kernel.testing import last_user_text
from tests import model_gateway
from tests.api.test_write_approval_policy import person
from tests.conftest import Answer, Json, sse_events

# How the provider treats each team's calls: refused every time, refused once and then answered, or answered.
TEAMS = {"team_a": "refused", "team_b": "once", "team_c": "once", "team_d": "answered", "team_e": "answered"}
CHATS = [(team, n) for team in TEAMS for n in range(4)]
MARK = re.compile(r"team_[a-e]-\d")


def names_its_chat(messages: list[Json], _tools: list[Json]) -> Answer:
    found = MARK.search(last_user_text(messages))
    return f"The answer for {found.group() if found else 'no chat'}."


async def test_a_busy_provider_ends_only_the_refused_teams_chats_and_says_so(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    answered, hits = model_gateway.provider, Counter[str]()

    def busy(script: model_gateway.ScriptedModel) -> httpx.AsyncClient:
        inner = answered(script)

        async def handle(request: httpx.Request) -> httpx.Response:
            found = MARK.search(request.content.decode())
            if found:
                # Only the reply's own call offers tools; a refused memory call would leave the reply untouched.
                hits[found.group()] += "tools" in json.loads(request.content)
                rule = TEAMS[found.group().split("-")[0]]
                if rule == "refused" or (rule == "once" and hits[found.group()] == 1):
                    body = {"error": {"message": "Too many requests", "code": "rate_limit_exceeded"}}
                    return httpx.Response(429, json=body, headers={"Retry-After": "1"})
            return await inner.post(str(request.url), content=request.content, headers=dict(request.headers))

        return httpx.AsyncClient(transport=httpx.MockTransport(handle))

    monkeypatch.setattr(model_gateway, "provider", busy)
    # The alias each team's Ops Assistant runs on.
    monkeypatch.setattr(model_gateway, "ALIAS", "assistant")
    async with model_gateway.platform_through_gateway(database_url, names_its_chat) as client:
        opened: list[tuple[str, dict[str, str]]] = []
        for team, n in CHATS:
            me = person(f"usr_{team}_{n}", [team], role="builder")
            made = await client.post("/chat/threads", json={"kbIds": []}, headers=me)
            assert made.status_code == 201, made.text
            opened.append((f"/chat/threads/{made.json()['data']['id']}", me))

        async def ask(mark: str, url: str, me: dict[str, str]) -> tuple[str, str]:
            """How the chat's last message reads after a reload: its error code or none, and its text."""
            sent = await client.post(
                f"{url}/messages",
                json={"content": f"Tell me about {mark}"},
                headers={**me, "Accept": "text/event-stream"},
            )
            last = sse_events(sent.text)[-1]
            assert last["type"] in ("done", "error"), last
            reply = (await client.get(url, headers=me)).json()["data"]["messages"][-1]
            assert reply["role"] == "assistant", json.dumps(reply)
            return reply.get("errorCode") or "", reply.get("error") or reply["content"]

        asked = zip(CHATS, opened, strict=True)
        found = await asyncio.gather(*(ask(f"{team}-{n}", url, me) for (team, n), (url, me) in asked))
    for (team, n), (code, text) in zip(CHATS, found, strict=True):
        if TEAMS[team] == "refused":
            assert code == "provider_rate_limited" and text, (team, n, code, text)
        else:
            assert (code, MARK.findall(text)) == ("", [f"{team}-{n}"]), (team, n, code, text)
