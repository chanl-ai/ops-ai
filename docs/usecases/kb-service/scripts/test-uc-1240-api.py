# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1240 search says when nothing answers, api layer: docs/usecases/knowledge/search-says-when-nothing-answers.md.
Runs on the stack `make up` started, as the seeded builder, on the stack's scripted model. What the run makes carries
its own prefix and is deleted."""

from __future__ import annotations

import json
from typing import Any

from usecase_harness import check, client, data, finish, new_agent, person, scratch, sse

NO_ANSWER = "The payments desk has nothing written on that; ask the desk on extension 2200."
ASKED = "what does a wire cost"
OTHER_SUBJECT = "who won the football match"
FEES = "A domestic wire costs 25 dollars. An international wire costs 45 dollars."
LIMITS = "A person may send at most 10,000 dollars a day without a second approval."
# One document of three sections. The first answers in other words; the other two repeat the question's words.
ANSWERING = "Sending money to another bank the same day is charged 25 dollars for each transfer."
LONG = (
    f"## Charges\n\n{ANSWERING}\n\n"
    "## Wire forms\n\nA wire form says what a wire is, what a wire does and what each line of the form is for.\n\n"
    "## Wire glossary\n\nWire: a transfer. Cost: what a wire does to the sender's balance on the day the wire leaves."
)


def page(k: Any, src: str, name: str, title: str, text: str) -> None:
    data(k.post(f"/v1/sources/{src}/items", json={"name": name, "title": title, "text": text}))


def search(k: Any, kbs: list[str], question: str, **more: Any) -> dict[str, Any]:
    res = k.post("/v1/knowledge-bases/search", json={"kbIds": kbs, "question": question, **more})
    found = (data(res) or {}) if res.status_code == 200 else {}
    return {"http": res.status_code, "said": res.text[:300] if res.status_code != 200 else "", **found}


def agent_reply(ag: Any, agent: str, kb_name: str, question: str) -> dict[str, Any]:
    """One question on a new test conversation: the reply the person reads and its citations."""
    thread = data(ag.post("/chat/threads", json={"agentId": agent, "kbIds": [], "test": True})) or {}
    res = ag.post(
        f"/chat/threads/{thread.get('id')}/messages",
        json={"content": f"call search_knowledge {json.dumps({'query': question, 'collections': [kb_name]})}"},
        timeout=120,
    )
    stored = (data(ag.get(f"/chat/threads/{thread.get('id')}")) or {}).get("messages") or [{}]
    return {
        "reply": str(stored[-1].get("content") or ""),
        "citations": stored[-1].get("citations") or [],
        "events": [e.get("type") for e in (sse(res.text) if res.status_code == 200 else [])][-6:],
    }


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k, client("agents", "builder", run) as ag:
        base = data(k.post("/v1/knowledge-bases", json={"name": run.name("payments"), "owner": person("builder")}))
        src = data(k.post("/v1/sources", json={"type": "text", "name": run.name("payments-pages"), "kbIds": [base["id"]]}))
        page(k, src["id"], "fees.md", "Wire fees", f"## Wire fees\n\n{FEES}")
        page(k, src["id"], "limits.md", "Wire limits", f"## Wire limits\n\n{LIMITS}")
        k.patch(f"/v1/knowledge-bases/{base['id']}", json={"answer": {"withholdUncited": True, "noAnswerMessage": NO_ANSWER}})

        # 1 A question the base answers.
        hit = search(k, [base["id"]], ASKED)
        titles = [p.get("title") for p in hit.get("passages") or []]
        check("1 the fees page comes first for a question it answers", titles[:1] == ["Wire fees"], {"http": hit["http"], "titles": titles})
        check("1b search says the question has an answer", hit.get("noAnswer") is False, {"noAnswer": hit.get("noAnswer", "not in the reply")})

        # 2 A question on another subject: search says nothing answers, and still says what ran and what it cost.
        miss = search(k, [base["id"]], OTHER_SUBJECT)
        check(
            "2 search says nothing answers another subject, with its lanes and cost",
            miss.get("noAnswer") is True and bool((miss.get("lanes") or {}).get("ran")) and "cost" in miss,
            {"noAnswer": miss.get("noAnswer", "not in the reply"), "lanes": miss.get("lanes"), "cost": miss.get("cost")},
        )

        # 3 The query route and an agent on this base both decline in the base's words, citing nothing.
        asked = data(k.post(f"/v1/knowledge-bases/{base['id']}/query", json={"question": OTHER_SUBJECT})) or {}
        check(
            "3 the query route declines in the base's words with no citation",
            asked.get("answer") == NO_ANSWER and not asked.get("citations"),
            {key: asked.get(key) for key in ("answer", "citations", "noAnswer")},
        )
        model = data(ag.get("/v1/model-aliases"))[0]["name"]
        spec = new_agent(run.name("payments-helper"), "Answers staff questions about payments", model=model, allTeamKnowledgeBases=True)
        agent = data(ag.post("/v1/agents", json=spec)) or {}
        told = agent_reply(ag, agent.get("id", ""), base["name"], OTHER_SUBJECT)
        check("3b an agent on this base declines in the base's words with no citation", told["reply"] == NO_ANSWER and not told["citations"], told)

        # 4 The piece that answers in other words stays in the first five beside two pieces that repeat the words.
        long_base = data(k.post("/v1/knowledge-bases", json={"name": run.name("transfers"), "owner": person("builder")}))
        long_src = data(k.post("/v1/sources", json={"type": "text", "name": run.name("transfers-pages"), "kbIds": [long_base["id"]]}))
        page(k, long_src["id"], "transfers.md", "Transfers", LONG)
        deep = search(k, [long_base["id"]], ASKED)
        texts = [str(p.get("text")) for p in deep.get("passages") or []]
        check("4 the answering piece is in the first five", any(ANSWERING in t for t in texts[:5]), {"http": deep["http"], "first five": [t[:80] for t in texts[:5]]})

        # 5 Two bases with limits of 2 and 8, asked together, both return passages.
        k.patch(f"/v1/knowledge-bases/{base['id']}", json={"retrieval": {"chunkLimit": 2}})
        k.patch(f"/v1/knowledge-bases/{long_base['id']}", json={"retrieval": {"chunkLimit": 8}})
        two = search(k, [base["id"], long_base["id"]], ASKED)
        from_bases = {p.get("kbId") for p in two.get("passages") or []}
        check("5 two bases with limits 2 and 8 both return passages", from_bases == {base["id"], long_base["id"]}, {"http": two["http"], "bases": sorted(map(str, from_bases))})

        # 6 One search narrowed to a source with a limit of 3, then the same search without them.
        narrow = search(k, [base["id"], long_base["id"]], ASKED, sourceIds=[long_src["id"]], limit=3)
        narrowed = narrow.get("passages") or []
        again = search(k, [base["id"], long_base["id"]], ASKED)
        check(
            "6 a source filter and a limit of 3 hold for one search only",
            narrow["http"] == 200
            and 0 < len(narrowed) <= 3
            and {p.get("kbId") for p in narrowed} == {long_base["id"]}
            and {p.get("kbId") for p in again.get("passages") or []} == {base["id"], long_base["id"]},
            {"http": narrow["http"], "said": narrow["said"], "narrowed": len(narrowed), "after": len(again.get("passages") or [])},
        )

        # 7 No score is above 1: a passage's own, and each lane's.
        scores = [
            (p.get("title"), name, value)
            for found in (hit, deep, two)
            for p in found.get("passages") or []
            for name, value in [("score", p.get("score")), *(p.get("lanes") or {}).items()]
        ]
        over = [s for s in scores if not isinstance(s[2], (int, float)) or s[2] > 1]
        check("7 no score shown is above 1", bool(scores) and not over, {"scores": len(scores), "over": over})
    finish()


if __name__ == "__main__":
    main()
