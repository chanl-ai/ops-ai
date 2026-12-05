# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-963 a builder brings an agent in from a file or a blank start, api layer:
docs/usecases/agents-service/a-builder-brings-an-agent-in.md, steps 1 to 3."""

from __future__ import annotations

import secrets
from typing import Any

from usecase_harness import TEAM, agents, check, data, finish

FILE: dict[str, Any] = {
    "apiVersion": "ops.ai/v2",
    "name": f"Clinic rebooking desk {secrets.token_hex(2)}",
    "role": "Rebooks missed appointments.",
    "toolIds": ["no_such_tool"],
}


def problem_paths(body: dict[str, Any]) -> list[str]:
    return [str(p.get("path")) for p in body.get("problems") or []]


with agents() as api:
    checked = data(api.post("/v1/agents/spec/validate", json={"spec": FILE}, headers=TEAM)) or {}
    check("1 a spec naming a tool the team lacks fails the check at its path", checked.get("ok") is False and "/toolIds/0" in problem_paths(checked), checked)

    before = (data(api.get("/v1/agents", params={"pageSize": 200}, headers=TEAM)) or {}).get("total")
    refused = api.post("/v1/agents", json={"spec": FILE}, headers=TEAM)
    after = (data(api.get("/v1/agents", params={"pageSize": 200}, headers=TEAM)) or {}).get("total")
    check("2 creating it is refused at the same path and nothing is saved", 400 <= refused.status_code < 500 and "/toolIds/0" in refused.text and before == after, {"status": refused.status_code, "body": refused.text[:300], "before": before, "after": after})

    blank = {"apiVersion": "ops.ai/v2", "name": f"Blank desk {secrets.token_hex(2)}", "role": "Answers clinic questions."}
    made = api.post("/v1/agents", json={"spec": blank}, headers=TEAM)
    agent = str((data(made) or {}).get("id"))
    back = data(api.get(f"/v1/agents/{agent}/spec", headers=TEAM)) or {}
    spec = back.get("spec") or back
    check("3 a name and a role create an agent that reads back as typed", made.status_code == 201 and spec.get("name") == blank["name"] and spec.get("role") == blank["role"], {"status": made.status_code, "back": str(back)[:300]})

finish()
