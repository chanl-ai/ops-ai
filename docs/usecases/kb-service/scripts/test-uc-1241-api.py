# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1241 an agent set to search all of its team's knowledge bases declines an uncited answer, api layer:
docs/usecases/knowledge/an-agent-on-all-team-knowledge.md. Runs on the stack `make up` started, as the seeded builder,
on the stack's scripted model: a message `call search_knowledge {...}` makes the model call the tool, and with no rule
for the result it answers in words that cite no passage. What the run makes carries its own prefix and is deleted."""

from __future__ import annotations

import json
from typing import Any

from usecase_harness import check, client, data, finish, new_agent, person, scratch, sse

NO_ANSWER = "The records desk has nothing written on that; ask the desk on extension 4410."
FACT = "The records room closes at 3 pm on Fridays."
QUESTION = "When does the records room close on Fridays?"
# What the scripted model says of a tool result it has no rule for: its own words, with no [n] marker.
UNCITED = "read the tool result"


def ask(ag: Any, agent: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """One question on a new test conversation with the agent: the search the turn made and the reply the person reads."""
    thread = data(ag.post("/chat/threads", json={"agentId": agent, "kbIds": [], "test": True})) or {}
    res = ag.post(
        f"/chat/threads/{thread.get('id')}/messages",
        json={"content": f"call search_knowledge {json.dumps(arguments)}"},
        timeout=120,
    )
    events = sse(res.text) if res.status_code == 200 else []
    searches = [e["call"] for e in events if e.get("type") == "tool_end" and e["call"].get("name") == "search_knowledge"]
    stored = (data(ag.get(f"/chat/threads/{thread.get('id')}")) or {}).get("messages") or [{}]
    output = (searches[0].get("output") if searches else None) or {}
    return {
        "status": res.status_code,
        "reply": str(stored[-1].get("content") or ""),
        "citations": stored[-1].get("citations") or [],
        "output": output if isinstance(output, dict) else {"raw": output},
        "events": [e.get("type") for e in events],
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
        # 1 The base, its one page, and its answer settings: an uncited answer is withheld and this message said.
        base = data(k.post("/v1/knowledge-bases", json={"name": run.name("records-desk"), "owner": person("builder")}))
        src = data(k.post("/v1/sources", json={"type": "text", "name": run.name("records-pages"), "kbIds": [base["id"]]}))
        data(k.post(f"/v1/sources/{src['id']}/items", json={"name": "opening-hours", "title": "Opening hours", "text": f"## Records room\n\n{FACT}"}))
        k.patch(f"/v1/knowledge-bases/{base['id']}", json={"answer": {"withholdUncited": True, "noAnswerMessage": NO_ANSWER}})
        rule = (data(k.get(f"/v1/knowledge-bases/{base['id']}")) or {}).get("answer") or {}
        check(
            "1 the base withholds an uncited answer and has its own no-answer message",
            rule.get("withholdUncited") is True and rule.get("noAnswerMessage") == NO_ANSWER,
            rule,
        )

        # 2 An agent that names no knowledge base and searches every base of its team.
        model = data(ag.get("/v1/model-aliases"))[0]["name"]
        spec = new_agent(run.name("records-helper"), "Answers staff questions from the team's knowledge", model=model, allTeamKnowledgeBases=True)
        agent = data(ag.post("/v1/agents", json=spec)) or {}
        saved = (data(ag.get(f"/v1/agents/{agent.get('id')}/spec")) or {}).get("spec") or {}
        check(
            "2 the agent names no knowledge base and searches all of its team's",
            saved.get("allTeamKnowledgeBases") is True and not saved.get("collections"),
            {key: saved.get(key) for key in ("allTeamKnowledgeBases", "collections")},
        )

        # 3 and 4 The search the agent makes in the new base finds the page; the model's answer cites nothing, so the
        # person reads the base's own message.
        held = ask(ag, agent["id"], {"query": QUESTION, "collections": [base["name"]]})
        check(
            "3 the agent's search finds the page and brings the base's answer settings with it",
            any(FACT in str(p.get("text")) for p in held["output"].get("passages") or [])
            and ((held["output"].get("answers") or {}).get(base["id"]) or {}).get("noAnswerMessage") == NO_ANSWER,
            {"output": held["output"], "events": held["events"][-6:], "status": held["status"]},
        )
        check(
            "4 the uncited answer is withheld and the person reads the base's no-answer message",
            held["reply"] == NO_ANSWER and UNCITED not in held["reply"],
            held["reply"],
        )

        # 5 With no base named the search covers every base of the team, each with a message of its own: still no
        # uncited answer reaches the person.
        wide = ask(ag, agent["id"], {"query": QUESTION})
        messages = {str(a.get("noAnswerMessage")) for a in (wide["output"].get("answers") or {}).values()}
        check(
            "5 searching every base of the team, the reply is a searched base's no-answer message, never the uncited text",
            base["id"] in (wide["output"].get("answers") or {}) and wide["reply"] in messages and UNCITED not in wide["reply"],
            {"reply": wide["reply"], "bases": sorted(wide["output"].get("answers") or {})},
        )

        # 6 Non-vacuous: the same base no longer withholding, the same question gets the model's uncited words.
        k.patch(f"/v1/knowledge-bases/{base['id']}", json={"answer": {"withholdUncited": False}})
        said = ask(ag, agent["id"], {"query": QUESTION, "collections": [base["name"]]})
        check(
            "6 with withholding off the same question is answered in the model's uncited words",
            UNCITED in said["reply"] and NO_ANSWER not in said["reply"] and not said["citations"],
            said["reply"],
        )
    # The sweep runs when the scratch block ends, so what is left is read after it, from fresh clients.
    check("7 everything the run made is gone from the team", not left_behind(run.prefix), left_behind(run.prefix))
    finish()


if __name__ == "__main__":
    main()
