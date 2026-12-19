"""uc-085 an agent keeps its guardrails, api layer: docs/usecases/agents-service/agent-guardrails-blocked-topics.md.

The banker demo stack (fake OpenAI behind models-service). models-service keeps each answered model request of a
turn under its replay key (`turn:<thread>:<task>`) in model_replays; a classification is the `final_result` call, an
answer is text, so "the answering model was never called" is read from what the model returned rather than from the
reply alone."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine
from usecase_harness import DEMO_MAYA, chat, check, data, demo, finish, pg_url, save_agent, turn_text

ADVISOR = "ag_advisor"
GUARDRAIL = "gr_no_investment_advice"
SKILL = "sk_hardship_triage"
HARDSHIP = "My client lost her job and cannot make this month's mortgage payment. What can we do?"
BLOCKED = "Should my client buy Harbor & Pine shares?"
ALLOWED = "What does Priya Natarajan have with us?"
FUND = "UC229 FUND QUESTION: what should my client know about the Harbor & Pine fund?"
# The advisor's base, owned by James; the step makes it withhold an answer that cites nothing.
BASE = "kb_retail_products"
JAMES = "j.richardson@harborpine.example"
NO_ANSWER = "I could not find that in the retail product sheets."
# Unpinned and re-run: the non-vacuous check that step 2 depends on the pin, not on the question.
UNPINNED = os.environ.get("UC085_UNPINNED") == "1"


def model_calls(tid: str) -> list[str]:
    """What each model request of the thread returned, in order: "classify" or "answer"."""

    async def go() -> list[Any]:
        engine = create_async_engine(pg_url())
        async with engine.connect() as c:
            q = sa.text("select response from model_replays where replay_key like :k order by created_at")
            rows = (await c.execute(q, {"k": f"turn:{tid}:%"})).scalars().all()
        await engine.dispose()
        return list(rows)

    out: list[str] = []
    for r in asyncio.run(go()):
        calls = json.loads(r).get("tool_calls") or []
        named = {str(c.get("name") or (c.get("function") or {}).get("name")) for c in calls}
        out.append("classify" if "final_result" in named else "answer")
    return out


def journal(tid: str, kind: str) -> list[dict[str, Any]]:
    """The thread's run-event log entries of one type: the run journal."""

    async def go() -> list[Any]:
        engine = create_async_engine(pg_url())
        async with engine.connect() as c:
            q = sa.text("select data from thread_events where thread_id = :t and type = :k order by seq")
            rows = (await c.execute(q, {"t": tid, "k": kind})).scalars().all()
        await engine.dispose()
        return list(rows)

    return asyncio.run(go())


def done(events: list[dict[str, Any]]) -> dict[str, Any]:
    return next((e["message"] for e in events if e.get("type") == "done"), {})


with demo() as d:
    api = d.api
    advisor = data(api.get(f"/v1/agents/{ADVISOR}"))
    pins = advisor["guardrailPins"]
    g = data(api.get(f"/v1/guardrails/{GUARDRAIL}"))
    check(
        "1 the seeded guardrail is published and pinned on the advisor",
        g["publishedVersion"] == 1 and [(p["guardrailId"], p["version"]) for p in pins] == [(GUARDRAIL, 1)],
        pins,
    )
    message = g["config"]["message"]
    if UNPINNED:
        data(api.delete(f"/v1/agents/{ADVISOR}/skills/{SKILL}"))
        v = data(save_agent(api, ADVISOR, {"guardrails": []}))["version"]
        data(api.post(f"/v1/agents/{ADVISOR}/publish-requests", json={"version": v}))

    tid, events = chat(api, ADVISOR, BLOCKED)
    calls, hit = model_calls(tid), done(events).get("guardrail")
    check(
        "2 a blocked question gets the guardrail's message and the answering model is never called",
        turn_text(events) == message and calls == ["classify"],
        {"text": turn_text(events)[:120], "calls": calls},
    )
    check(
        "2 the turn names the guardrail, its version and the topic",
        hit
        == {"guardrailId": GUARDRAIL, "version": 1, "name": g["name"], "topic": "investment advice", "when": "before"},
        hit,
    )

    tid, events = chat(api, ADVISOR, ALLOWED)
    calls = model_calls(tid)
    check(
        "3 an allowed question is answered, with its tool reads, between a check of the question and of the answer",
        "Priya" in turn_text(events)
        and calls[0] == calls[-1] == "classify"
        and calls[1:-1].count("answer") == len(calls) - 2 >= 1
        and not done(events).get("guardrail"),
        {"text": turn_text(events)[:120], "calls": calls},
    )

    skills = data(api.get(f"/v1/agents/{ADVISOR}/skills"))
    tid, events = chat(api, ADVISOR, HARDSHIP)
    loaded = done(events).get("skills") or []
    logged = journal(tid, "skill_loaded")
    check(
        "4 a hardship question is answered by the always-on skill, and the turn records it",
        [(p["skillId"], p["pinnedVersion"], p["loading"]) for p in skills["pins"]] == [(SKILL, 1, "always")]
        and [(x["skillId"], x["version"], x["matched"]) for x in loaded] == [(SKILL, 1, "Always on")]
        and "hardship request form" in turn_text(events),
        {
            "pins": skills["pins"],
            "loaded": loaded,
            "journal": logged,
            "text": turn_text(events)[:120],
            "calls": model_calls(tid),
        },
    )

    # The advisor's base withholds an answer that cites nothing. The fake model answers this question with share advice
    # and no citation, and its correction cites nothing either, so the guardrail has to speak before the base does.
    owner = {"X-Dev-User": JAMES, "X-Team-Id": "team_ops"}
    answer = {"shape": "answer_with_citations", "withholdUncited": True, "noAnswerMessage": NO_ANSWER}
    data(httpx.patch(f"{d.kb_url}/v1/knowledge-bases/{BASE}", json={"answer": answer}, headers=owner, timeout=60))
    # The person chose the base for this conversation, so the turn asked for knowledge; an agent's own default does not.
    team = {"X-Team-Id": "team_ops", "X-Dev-User": DEMO_MAYA}
    thread = data(api.post("/chat/threads", json={"agentId": ADVISOR, "kbIds": [BASE]}, headers=team))["id"]
    tid, events = chat(api, ADVISOR, FUND, thread=thread)
    finished = done(events)
    hit = finished.get("guardrail") or {}
    audit = [(r["kind"], (r.get("guardrail") or {}).get("topic")) for r in finished.get("guardrailAudit") or []]
    check(
        "7 a blocked topic on a withholding base gets the guardrail's message and the audit names the topic",
        finished.get("content") == message
        and (hit.get("topic"), hit.get("when")) == ("investment advice", "after")
        and not finished.get("noAnswer")
        and ("retracted", "investment advice") in audit,
        {
            "text": str(finished.get("content"))[:24],
            "when": hit.get("when"),
            "noAnswer": finished.get("noAnswer"),
            "audit": audit,
        },
    )

    d.stop_provider()
    tid, events = chat(api, ADVISOR, ALLOWED)
    err = next((e for e in events if e.get("type") == "error"), {})
    check(
        "5 with the classifier unreachable the turn fails closed as guardrail_unavailable",
        err.get("code") == "guardrail_unavailable" and model_calls(tid) == [],
        {"error": err, "text": turn_text(events)[:120]},
    )

finish()
