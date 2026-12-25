# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1241 an agent narrows its knowledge search to one collection, api layer:
docs/usecases/knowledge/an-agent-narrows-its-knowledge-search.md. Runs on the stack `make up` started, as the seeded
builder, on the stack's scripted model: a message `call search_knowledge {...}` makes the model call the tool with those
arguments, so each check reads what the tool gave the agent. What the run makes carries its own prefix and is deleted."""

from __future__ import annotations

import json
from typing import Any

from usecase_harness import check, client, data, finish, new_agent, person, scratch, sse

QUESTION = "What does a replacement cost?"
# What the tool says of a limit outside 1 to 20.
REFUSAL = "limit is a whole number from 1 to 20."
# One page per collection, both matching the question; each fee names its page.
PAGES = {
    "cards": ("Card fees", "A replacement debit card costs 12 dollars."),
    "wires": ("Wire fees", "A replacement wire confirmation costs 7 dollars."),
}


def search(ag: Any, agent: str, kb: str, **narrowing: Any) -> dict[str, Any]:
    """One search the agent makes on a new test conversation, in the knowledge base named `kb` (the tool's
    `collections`): the tool call's status and what it gave the agent."""
    thread = data(ag.post("/chat/threads", json={"agentId": agent, "kbIds": [], "test": True})) or {}
    res = ag.post(
        f"/chat/threads/{thread.get('id')}/messages",
        json={"content": f"call search_knowledge {json.dumps({'query': QUESTION, 'collections': [kb], **narrowing})}"},
        timeout=120,
    )
    events = sse(res.text) if res.status_code == 200 else []
    calls = [e["call"] for e in events if e.get("type") == "tool_end" and e["call"].get("name") == "search_knowledge"]
    call = calls[0] if calls else {}
    output = call.get("output")
    return {
        "http": res.status_code,
        "status": call.get("status"),
        "texts": sorted(str(p.get("text")) for p in (output.get("passages") or [])) if isinstance(output, dict) else [],
        "said": json.dumps(output if output is not None else call.get("error")),
        "events": [e.get("type") for e in events][-6:],
    }


def left_behind(prefix: str) -> list[str]:
    """What the builder's team still lists under the run's prefix once the sweep has run."""
    found: list[str] = []
    with client("kb", "builder") as k:
        for path in ("/v1/knowledge-bases", "/v1/sources"):
            rows = (data(k.get(path, params={"search": prefix, "pageSize": 100})) or {}).get("data", [])
            found += [r["name"] for r in rows if r["name"].startswith(prefix)]
    with client("agents", "builder") as ag:
        rows = (data(ag.get("/v1/agents", params={"search": prefix, "pageSize": 100})) or {}).get("data", [])
        found += [r["name"] for r in rows if str(r.get("name", "")).startswith(prefix)]
    return found


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k, client("agents", "builder", run) as ag:
        # 1 One base, two sources, each in its own collection with one page.
        base = data(k.post("/v1/knowledge-bases", json={"name": run.name("fees"), "owner": person("builder")}))
        kept: dict[str, str] = {}
        for collection, (title, text) in PAGES.items():
            src = data(k.post("/v1/sources", json={"type": "text", "name": run.name(f"{collection}-pages"), "collection": collection, "kbIds": [base["id"]]}))
            data(k.post(f"/v1/sources/{src['id']}/items", json={"name": collection, "title": title, "text": f"## {title}\n\n{text}"}))
            kept[collection] = str((data(k.get(f"/v1/sources/{src['id']}")) or {}).get("collection"))
        check("1 each source carries its collection", kept == {"cards": "cards", "wires": "wires"}, kept)

        # 2 An agent that searches its team's bases. Its call names the base in the tool's `collections`, which are
        # knowledge bases; `collection` is the label a source carries inside one. An agent given the base by name would
        # be handed its passages before the model speaks, and the stack's scripted model then answers without a call.
        model = data(ag.get("/v1/model-aliases"))[0]["name"]
        spec = new_agent(run.name("fees-helper"), "Answers staff questions about fees", model=model, allTeamKnowledgeBases=True)
        agent = data(ag.post("/v1/agents", json=spec)) or {}
        both = search(ag, agent.get("id", ""), base["name"])
        everything = sorted(text for _, text in PAGES.values())
        check("2 a search that names no collection returns both pages", both["texts"] == everything, both)

        # 3 The same question narrowed to one collection returns that collection's page alone.
        wires = search(ag, agent.get("id", ""), base["name"], collection="wires")
        check("3 narrowed to the wires collection, only the wire page returns", wires["texts"] == [PAGES["wires"][1]], wires)
        cards = search(ag, agent.get("id", ""), base["name"], collection="cards")
        check("4 narrowed to the cards collection, only the card page returns", cards["texts"] == [PAGES["cards"][1]], cards)

        # 5 A limit of 1 returns one passage; 0 and 21 are refused in words that name the field.
        one = search(ag, agent.get("id", ""), base["name"], limit=1)
        check("5 a limit of 1 returns one passage", len(one["texts"]) == 1, one)
        refused = {n: search(ag, agent.get("id", ""), base["name"], limit=n) for n in (0, 21)}
        check(
            "6 a limit of 0 or 21 is refused, naming limit, and returns no passage",
            all(not r["texts"] and REFUSAL in r["said"] and r["status"] == "failed" for r in refused.values()),
            refused,
        )
    # The sweep runs when the scratch block ends, so what is left is read after it, from fresh clients.
    check("7 everything the run made is gone from the team", not left_behind(run.prefix), left_behind(run.prefix))
    finish()


if __name__ == "__main__":
    main()
