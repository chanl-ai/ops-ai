# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1331 A follow-up knows what the agent looked up, api layer:
docs/usecases/agents-service/a-follow-up-knows-what-the.md.

Own services on a fresh database: kb-service on the fixture policies, tools-service, models-service and agents-service.
MODE=mock (default) answers with the fake OpenAI, which gives the follow-up's answer only when the request still carries
the first search's result. MODE=real asks a real model instead: PROVIDER=openai (default) or anthropic."""

from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import httpx
from main_chains import REAL, real_calls_approved
from usecase_harness import (
    agents,
    check,
    data,
    dev_user,
    every_page,
    fake_openai,
    finish,
    in_team,
    kb,
    models,
    new_agent,
    seed_fixture_knowledge,
    service_headers,
    sse,
    tools,
)

TEAM = in_team("team_ops")
ADMIN = dev_user("n.petrov@harborpine.example", team="team_security")
RUN = uuid.uuid4().hex[:6]
ALIAS = f"follow-up-{RUN}"
# Provider, address, model, the variable its key is in, and list price per million tokens in and out.
REAL_MODELS = {
    "openai": ("https://api.openai.com/v1", "gpt-5.4-mini", "OPENAI_API_KEY", ("0.75", "4.50")),
    "anthropic": ("https://api.anthropic.com/v1", "claude-haiku-5-5", "ANTHROPIC_API_KEY", ("0.10", "0.50")),
}
FIRST = "Search our knowledge for the daily wire limit of a personal account. What is it?"
FOLLOW_UP = "Without searching again: what did you look up for my last question, and which figure did you find?"
RULES = [
    {"when": "daily wire limit", "tool": "search_knowledge", "arguments": {"query": "daily wire limit personal account"}},
    {"when": "daily wire limit", "after": "search_knowledge", "result": r"(?P<sum>\$25,000)", "text": "The limit is {sum}."},
    {"when": "what did you look up", "known": r"(?P<sum>\$25,000)", "text": "I looked up the daily wire limit and found {sum}."},
    {"when": "what did you look up", "text": "I have no record of a search."},
]
DENIES = re.compile(
    r"(?i)no record|(did not|didn.t|have not|haven.t|never) (actually |yet )?(search|look|us|call|perform|run|mak)"
)


def say(api: httpx.Client, thread: str, text: str) -> dict[str, Any]:
    """One message; the reply as a reload of the chat reads it."""
    res = api.post(
        f"/chat/threads/{thread}/messages",
        json={"content": text},
        headers={**TEAM, "Accept": "text/event-stream"},
        timeout=120,
    )
    events = sse(res.text) if res.status_code == 200 else [{"type": "error", "message": res.text[:300]}]
    reply = data(api.get(f"/chat/threads/{thread}", headers=TEAM))["messages"][-1]
    failed = [e for e in events if e["type"] == "error"]
    return {"failed": failed, "tools": [c["name"] for c in reply.get("toolCalls") or []], "text": reply["content"]}


def connect(m: httpx.Client, url: str, model: str, key: str | None, price: tuple[str, str]) -> bool:
    """The account's connection to the model under test and the alias the agent names. No reply is printed."""
    kind = os.environ.get("PROVIDER", "openai") if REAL else "openai"
    body: dict[str, Any] = {"name": f"follow-up-{RUN}", "type": "openai-compatible", "baseUrl": url}
    if kind == "anthropic":
        body["type"] = "anthropic"
    if key:
        body |= {"keyRef": f"UC1331_{RUN}", "secrets": {"apiKey": key}}
    made = m.post("/v1/models/providers", json=body, headers=ADMIN)
    alias = m.post(
        "/v1/models/aliases",
        json={
            "name": ALIAS,
            "providerId": (data(made) or {}).get("id"),
            "modelId": model,
            "clearedSensitivity": "confidential",
            "inputPerMillion": price[0],
            "outputPerMillion": price[1],
        },
        headers=ADMIN,
    )
    return check(
        "0 the model is connected",
        (made.status_code, alias.status_code) == (201, 201),
        (made.status_code, alias.status_code, alias.json().get("error")),
    )


def main() -> None:
    calls = real_calls_approved() if REAL else 0
    with tempfile.TemporaryDirectory(prefix="uc1331-") as tmp:
        folder = Path(tmp) / "fake"
        folder.mkdir()
        (folder / "script.json").write_text(json.dumps({"models": ["fake-chat"], "rules": RULES}))
        with (
            nullcontext("") if REAL else fake_openai(folder) as fake,
            kb(Path(tmp) / "files") as knowledge,
            tools({"OPS_KB_URL": str(knowledge.base_url).rstrip("/")}) as gw,
            models() as models_url,
            httpx.Client(base_url=models_url, timeout=30) as m,
        ):
            seed_fixture_knowledge(str(knowledge.base_url), knowledge.files_url)
            if REAL:
                url, model, name, price = REAL_MODELS[os.environ.get("PROVIDER", "openai")]
                key = os.environ.get(name)
            else:
                url, model, key, price = fake, "fake-chat", None, ("0.1", "0.5")
            issued = m.post(
                "/v1/models/keys",
                # The key stops at the approved number of calls a minute and at 0.50 USD.
                json={"id": f"purpose:uc-1331-{RUN}", "kind": "purpose", "budget": "0.5", "rateLimitPerMinute": calls or 60},
                headers=service_headers("models"),
            )
            if not connect(m, url, model, key, price):
                return
            with agents(
                gateway_url=str(gw.base_url).rstrip("/"),
                kb_url=str(knowledge.base_url).rstrip("/"),
                models_url=models_url,
                models_key=data(issued)["secret"],
                model_alias=ALIAS,
            ) as api:
                spec = new_agent(
                    f"Policy Desk {RUN}",
                    "Answers policy questions",
                    model=ALIAS,
                    instructions="You answer questions about the bank's policies from its knowledge bases.",
                    toolIds=["search_knowledge"],
                    allTeamKnowledgeBases=True,
                )
                made = api.post("/v1/agents", json=spec, headers=TEAM)
                agent = data(made) or {}
                live = api.post(
                    f"/v1/agents/{agent.get('id')}/publish-requests",
                    json={"version": agent.get("version"), "note": "uc-1331"},
                    headers=TEAM,
                )
                thread = api.post("/chat/threads", json={"agentId": agent.get("id"), "kbIds": []}, headers=TEAM)
                if not check(
                    "1 a chat opens with an agent that may search the team's knowledge",
                    (made.status_code, live.status_code, thread.status_code) == (201, 201, 201),
                    (made.text[:300], live.text[:300], thread.text[:300]),
                ):
                    return
                tid = str(data(thread)["id"])
                first = say(api, tid, FIRST)
                check(
                    "2 the agent searches and answers with the figure from the policy",
                    "search_knowledge" in first["tools"] and "25,000" in first["text"],
                    first,
                )
                second = say(api, tid, FOLLOW_UP)
                check(
                    "3 asked what it looked up, the agent names its search and the figure, and searches nothing",
                    second["tools"] == [] and "25,000" in second["text"] and "wire" in second["text"].lower(),
                    second,
                )
                check(
                    "4 it does not deny the search it made",
                    bool(second["text"]) and DENIES.search(second["text"]) is None,
                    second,
                )
                rows = every_page(m, "/v1/models/calls", headers=service_headers("models"), threadId=tid)
                tokens = [sum(int(r.get(k) or 0) for r in rows) for k in ("inputTokens", "outputTokens")]
                cost = sum(float(r.get("cost") or 0) for r in rows)
                print(f"model {model}: {len(rows)} calls, {tokens[0]} tokens in, {tokens[1]} out, {cost:.6f} USD")
                if REAL:
                    print(f"first reply: {first['text']!r}\nfollow-up reply: {second['text']!r}")


main()
finish()
