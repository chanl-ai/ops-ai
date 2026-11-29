"""uc-731 guardrail names are unique per team, api layer: docs/usecases/agents-service/guardrail-names-per-team.md.

One team creates a guardrail of one name twice."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, scratch

RULE = {"name": "No investment advice", "topics": ["investment advice"], "message": "I can't give investment advice."}

with scratch() as run, client("agents", "builder", run) as api:
    RULE = {**RULE, "name": run.name("no-investment-advice")}
    mine: dict[str, Any] = data(api.post("/v1/guardrails", json=RULE))
    check("1 the first team's guardrail has the plain slug", mine.get("slug") == RULE["name"].lower(), mine)
    again = api.post("/v1/guardrails", json=RULE)
    check(
        "2 the same team making it again is told the name is taken",
        again.status_code == 409 and again.json()["error"]["code"] == "name_taken",
        again.text,
    )
finish()
