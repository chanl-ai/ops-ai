# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-962 a builder describes an agent and gets a draft, api layer:
docs/usecases/agents-service/a-builder-describes-an-agent-and.md, steps 1 to 6.

agents-service with its turns through models-service on the scripted provider, so each draft spends from a draft
budget at the gateway. The scripted provider answers a typed request with the JSON a message names (`answer {...}`), so
the description carries the drafter's answer; everything after it is the product's own: the server rules, the check, the
try and the create."""

from __future__ import annotations

import json
import secrets
from typing import Any

from usecase_harness import TEAM, agents, check, data, finish, models

NAME = f"Loan servicing desk {secrets.token_hex(2)}"
PROPOSED: dict[str, Any] = {
    "apiVersion": "ops.ai/v2",
    "name": NAME,
    "role": "Answers loan servicing questions and prepares payoff quotes.",
    "instructions": "Ask for the loan number first. Quote payoffs from the servicing system only.",
    "toolIds": ["lookup_account", "place_hold", "core_banking_close_loan"],
    "limits": {"budget": {"ceilingUsd": 900}},
    "hooks": {"beforeTool": ["pol_any"]},
}
ANSWER = {"reply": "Drafted a loan servicing desk.", "spec": PROPOSED, "why": {"tools": "It looks loans up."}}
DESCRIPTION = f"A desk for loan servicing questions and payoff quotes. answer {json.dumps(ANSWER)}"


def section(body: dict[str, Any], name: str) -> dict[str, Any]:
    return next((s for s in body.get("sections") or [] if s.get("name") == name), {})


with models() as models_url, agents(models_url=models_url, models_key="mk_dev_agents", model_alias="bank-standard",
                                    env={"OPS_AGENTS_BUILDER_ALIAS": "bank-standard"}) as api:
    first = api.post("/v1/agents/spec/draft", json={"description": DESCRIPTION}, headers=TEAM, timeout=120)
    drafted: dict[str, Any] = data(first) or {}
    spec: dict[str, Any] = drafted.get("spec") or {}
    check(
        "1 a description comes back as a draft spec, one section per part, nothing saved",
        first.status_code == 200 and spec.get("name") == NAME and len(drafted.get("sections") or []) == 13,
        first.text[:400],
    )
    check(
        "2 what the person may not use or set is left out, each with a note",
        spec.get("toolIds") == ["lookup_account", "place_hold"]
        and "core_banking_close_loan" in section(drafted, "tools").get("why", "")
        and "budget" not in (spec.get("limits") or {})
        and "hooks" not in spec,
        {"spec": spec, "tools": section(drafted, "tools"), "limits": section(drafted, "limits")},
    )
    checked = data(api.post("/v1/agents/spec/validate", json={"spec": spec}, headers=TEAM)) or {}
    check("3 the draft passes every rule a save checks", checked.get("ok") is True, checked)

    mine = {**spec, "instructions": "Mine: ask for the loan number, then quote."}
    again = api.post(
        "/v1/agents/spec/draft",
        json={"description": DESCRIPTION, "draft": mine, "accepted": ["instructions"], "message": "Shorter"},
        headers=TEAM,
        timeout=120,
    )
    revised: dict[str, Any] = data(again) or {}
    check(
        "4 a revise keeps the accepted instructions exactly as written",
        again.status_code == 200
        and (revised.get("spec") or {}).get("instructions") == mine["instructions"]
        and section(revised, "instructions").get("status") == "unchanged",
        again.text[:400],
    )

    say = 'call place_hold {"accountId": "ACC-1"}'
    # The automatic loop offers a write only after a plan, which one scripted call cannot make; a single-step agent
    # is offered it at once.
    trial = {**revised["spec"], "loop": {"kind": "single"}}
    tried = api.post("/v1/agents/spec/try", json={"spec": trial, "say": say}, headers=TEAM, timeout=120)
    turn: dict[str, Any] = data(tried) or {}
    check(
        "5 a try of the draft stops before the write and names where a live turn would wait",
        tried.status_code == 200 and (turn.get("wouldPause") or {}).get("tool") == "place_hold",
        tried.text[:400],
    )

    made = api.post("/v1/agents", json={"spec": revised["spec"]}, headers=TEAM)
    agent = str((data(made) or {}).get("id"))
    back = data(api.get(f"/v1/agents/{agent}/spec", headers=TEAM)) or {}
    # The export adds who answers for the agent, to read; the rest is the draft.
    document = {k: v for k, v in (back.get("spec") or {}).items() if k != "governance"}
    check(
        "6 one call creates the agent, and it reads back as the draft",
        made.status_code == 201 and document == {**revised["spec"], "id": agent},
        {"made": made.text[:300], "back": back.get("spec")},
    )

finish()
