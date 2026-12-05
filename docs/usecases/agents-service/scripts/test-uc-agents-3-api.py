# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-agents-3 an agent answers only from the knowledge bases it was given, api layer:
docs/usecases/agents-service/an-agent-answers-only-from-its-own-knowledge.md.

The knowledge and agents services on the target. A builder makes two knowledge bases in the team, one holding the
daily wire cap and one about card disputes, and two agents, each given one of them; an approver approves each publish.
Both agents are asked the wire cap. Everything the run makes is deleted."""

from __future__ import annotations

from typing import Any

import httpx
from usecase_harness import check, client, data, finish, new_agent, person, save_agent, scratch, sse

QUESTION = "What is the daily wire cap for a personal account?"
CAP = "31,700"
PAGES = {
    "payments": {"name": "wire-cap", "title": "Wire cap", "text": f"## Daily cap\n\nThe daily wire cap for a personal account is {CAP} dollars."},
    "cards": {"name": "card-disputes", "title": "Card disputes", "text": "## Window\n\nA card dispute is raised within 60 days of the statement."},
}  # fmt: skip


def base(k: httpx.Client, run: Any, topic: str) -> str:
    made = data(k.post("/v1/knowledge-bases", json={"name": run.name(topic), "owner": person("builder")}))
    text = data(k.post("/v1/sources", json={"type": "text", "name": run.name(f"{topic} notes"), "kbIds": [made["id"]]}))
    page = data(k.post(f"/v1/sources/{text['id']}/items", json=PAGES[topic]))
    assert page["item"]["status"] == "indexed", page
    return str(made["id"])


def live_agent(api: httpx.Client, approver: httpx.Client, run: Any, topic: str, kb_id: str) -> str:
    """An agent holding only `kb_id`, published: sent by the builder, approved by the approver when it waits."""
    made = data(api.post("/v1/agents", json=new_agent(run.name(f"{topic} desk"), "Answers banking questions")))
    saved = data(save_agent(api, made["id"], {"collections": [kb_id]}))
    asked = api.post(f"/v1/agents/{made['id']}/publish-requests", json={"version": saved["version"], "note": "uc-agents-3"})
    request = data(asked) or {}
    if request.get("status") not in ("approved", "published"):
        decided = approver.post(f"/v1/publish-requests/{request.get('id')}/decision", json={"decision": "approved"})
        assert decided.status_code == 200, decided.text[:300]
    return str(made["id"])


def ask(api: httpx.Client, agent_id: str, kb_id: str) -> tuple[list[dict[str, Any]], str]:
    """A chat on the agent's own base, as the console opens one, asked the wire cap: its citations and text."""
    opened = api.post("/chat/threads", json={"agentId": agent_id, "kbIds": [kb_id]})
    assert opened.status_code == 201, opened.text[:300]
    res = api.post(f"/chat/threads/{data(opened)['id']}/messages", json={"content": QUESTION}, timeout=120)
    events = sse(res.text)
    cited = next((e["citations"] for e in events if e.get("type") == "citations"), [])
    return cited, "".join(e.get("delta", "") for e in events if e.get("type") == "text")


with (
    scratch() as run,
    client("kb", "builder", run) as k,
    client("agents", "builder", run) as api,
    client("agents", "approver", run) as approver,
):
    payments, cards = base(k, run, "payments"), base(k, run, "cards")
    paying, carding = live_agent(api, approver, run, "payments", payments), live_agent(api, approver, run, "cards", cards)

    cited, text = ask(api, paying, payments)
    check(
        "1 an agent given the base that holds the answer cites it",
        any(c.get("title") == "Wire cap" and CAP in str(c.get("snippet")) for c in cited),
        {"cited": cited[:1], "text": text[:200]},
    )
    cited, text = ask(api, carding, cards)
    # Non-vacuous: step 1 shows the team holds the answer; an agent that searched every base of its team, or a chat
    # that fell back to them, cites the wire cap here too.
    check(
        "2 an agent not given that base never cites it or answers from it",
        all(c.get("title") != "Wire cap" for c in cited) and CAP not in text,
        {"cited": cited, "text": text[:200]},
    )
    held = api.post("/chat/threads", json={"agentId": carding, "kbIds": [payments]})
    check(
        "3 a chat cannot hand the agent a base it was not given",
        held.status_code in (403, 422) and "cannot search" in held.text,
        held.text[:200],
    )

finish()
