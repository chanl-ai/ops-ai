# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-018, api layer: docs/usecases/agents/build-and-chat-with-an-agent/page.md, checks 1 to 6. A builder drafts an
agent that names a model alias, edits it, tests it, publishes it, and a colleague who could not reach the draft chats
with it. The agent runs on the model alias its publisher chose, and an alias nobody serves is refused at publish.
The pause, delete and model-call log checks of the old scripts are service tests (see the page's Details). The run may make at most 5 model
calls (the test turn and the colleague's chat make two); the stack answers on the scripted model."""

from __future__ import annotations

from usecase_harness import OPS_ENV, check, client, data, finish, save_agent, scratch, sse

ASK = "What does the policy say about overdue control reviews?"
# The local stack serves a scripted alias; the roles team's chat is served by its default alias.
ALIAS = "default" if OPS_ENV == "staging" else "bank-assist"

with (
    scratch() as run,
    client("agents", "builder", run, budget=5) as builder,
    client("agents", "approver", run) as approver,
    client("agents", "viewer", run) as colleague,
):
    made = builder.post(
        "/v1/agents",
        json={"name": run.name("policy-desk"), "role": "Answers questions about the control policy", "model": ALIAS},
    )
    agent = data(made) if made.status_code == 201 else {}
    aid = agent.get("id")
    check(
        "1 a new agent is a draft, not published",
        made.status_code == 201 and agent.get("availability") == "not_published",
        made.text[:200],
    )

    # Paired with check 6: the same colleague, the same agent, refused before the publish and answered after it.
    early = colleague.post("/v1/threads", json={"graph": f"agent:{aid}"})
    check(
        "2 a colleague's chat with the draft is refused",
        early.status_code >= 400 and (early.json().get("error") or {}).get("code") == "agent_not_published",
        early.text[:200],
    )

    saved = save_agent(
        builder,
        aid,
        {"instructions": "Search the knowledge base before you answer.", "toolIds": ["search_knowledge"]},
    )
    edited = data(saved) if saved.status_code == 200 else {}
    tested = builder.post(f"/v1/agents/{aid}/test", json={"message": ASK})
    turn = (data(tested) if tested.status_code == 200 else None) or {}
    check(
        "3 the edit stays in the draft, and its test turn calls the tool on the alias its publisher chose",
        edited.get("publishedVersion") is None
        and [c["name"] for c in turn.get("toolCalls") or []] == ["search_knowledge"]
        and turn.get("model") == ALIAS,
        {"save": saved.status_code, "published": edited.get("publishedVersion"), "test": tested.status_code, "turn": turn or tested.text[:300]},
    )

    stray = data(
        builder.post(
            "/v1/agents",
            json={"name": run.name("policy-desk-draft"), "role": "Answers questions about the control policy", "model": "no-such-alias"},
        )
    )
    unserved = builder.post(f"/v1/agents/{stray['id']}/publish-requests", json={"version": stray["version"], "note": "x"})
    check(
        "4 a publish naming a model nobody serves is refused",
        unserved.status_code == 422 and (unserved.json().get("error") or {}).get("code") == "unknown_model_alias",
        unserved.text[:200],
    )

    asked = builder.post(
        f"/v1/agents/{aid}/publish-requests", json={"version": edited.get("version"), "note": "Ready for the card team"}
    )
    review = data(asked) if asked.status_code == 201 else {}
    # A team that asks for a second person's approval holds the publish until the approver decides it.
    if review.get("status") == "pending":
        approver.post(f"/v1/publish-requests/{review['id']}/decision", json={"decision": "approved"})
    graphs = {g["name"] for g in data(builder.get("/v1/graphs")) or []}
    check(
        "5 the publish is a review, and once it is approved the agent is served",
        review.get("kind") == "agent_publish" and f"agent:{aid}" in graphs,
        {"asked": asked.status_code, "status": review.get("status"), "served": f"agent:{aid}" in graphs},
    )

    thread = data(colleague.post("/chat/threads", json={"agentId": aid, "kbIds": []}))
    reply = colleague.post(f"/chat/threads/{thread['id']}/messages", json={"content": ASK})
    events = sse(reply.text) if reply.status_code == 200 else []
    tools = [e["call"]["name"] for e in events if e.get("type") == "tool_start"]
    text = "".join(e.get("delta", "") for e in events if e.get("type") == "text")
    check(
        "6 the colleague's chat is answered, not echoed, after the search the draft could not make",
        reply.status_code == 200
        and tools == ["search_knowledge"]
        and bool(text.strip())
        and ASK not in text,
        {"http": reply.status_code, "tools": tools, "types": [e.get("type") for e in events][:12]},
    )

finish()
