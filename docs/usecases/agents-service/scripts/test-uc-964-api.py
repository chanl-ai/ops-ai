"""uc-964 a workflow step waits for its plan to be approved, api layer:
docs/usecases/agents-service/a-workflow-step-waits-for-its.md, steps 1 to 7.

ai_steps_stack: platform-service, models-service on the fake OpenAI (ai-steps-fake-openai rules), agents-service and a
workflow worker. The agent's builder turned plan review on; the fake model plans on UC955-PLAN while the plan tool is
offered and answers in words once the plan is kept. No real model is called."""

from __future__ import annotations

import json
import os
import secrets
import time
from typing import Any

import httpx
from ai_steps_stack import OPS, ai_stack, definition, publish
from usecase_harness import check, data, finish, new_agent

# A reviewer of another team: holds reviews.decide there, not in team_ops, where the run is.
SECURITY = {"X-Dev-User": "Nadia Petrov", "X-Team-Id": "team_security"}
ENDED = ("succeeded", "failed", "cancelled")


def start(api: httpx.Client, wid: str) -> str:
    body = {"workflowId": wid, "mode": "live", "input": {"body": "UC955-PLAN A card payment I did not make."}}
    return str(data(api.post("/v1/runs", json=body, headers=OPS))["runId"])


def until(api: httpx.Client, run: str, statuses: tuple[str, ...]) -> dict[str, Any]:
    deadline = time.monotonic() + 120
    detail: dict[str, Any] = {}
    while time.monotonic() < deadline:
        detail = data(api.get(f"/v1/runs/{run}", headers=OPS))
        if detail["status"] in statuses:
            break
        time.sleep(0.5)
    return detail | {"byNode": {s.get("nodeId"): s for s in detail.get("steps") or []}}


# Read by the stack's agents-service and worker, started with this process's environment: the step runs the
# agent's own loop only with the agents_v2 install flag on.
os.environ["OPS_FLAGS"] = json.dumps(["agents_v2"])

with ai_stack("uc964") as (api, _people):
    made: dict[str, Any] = data(api.post("/v1/agents", json=new_agent(f"Dispute desk {secrets.token_hex(2)}", "Answers card disputes"), headers=OPS))
    aid = str(made["id"])
    path = f"/v1/agents/{aid}/spec"
    view: dict[str, Any] = data(api.get(path, headers=OPS))
    spec = {**view["spec"], "loop": {"kind": "plan_execute", "reviewPlan": True}}
    saved = api.put(path, json={"spec": spec, "baseVersion": view["version"], "baseDigest": view["digest"]}, headers=OPS)
    live = api.post(f"/v1/agents/{aid}/publish-requests", json={"version": data(saved).get("version")}, headers=OPS)
    check(
        "1 the builder turns plan review on and publishes the agent",
        saved.status_code == 200 and data(live).get("status") == "approved",
        f"{saved.status_code} {saved.text[:200]} {live.text[:200]}",
    )
    step = {
        "id": "reply",
        "type": "ops.ai.agent",
        "typeVersion": 1,
        "name": "Draft the reply",
        "parameters": {"agent": aid, "prompt": "Draft a reply.", "input": {"text": "$.input.body"}},
    }
    wires = [("start", "payload", "reply"), ("reply", "ok", "end_done"), ("reply", "error", "end_failed")]
    publish(api, definition("uc955_dispute", [step], wires))

    run = start(api, "uc955_dispute")
    waiting = until(api, run, ("waiting", *ENDED))
    review = data(api.get(f"/reviews/{run}", headers=OPS))
    check(
        "2 the run waits at the agent step with its plan in Human Tasks",
        waiting["status"] == "waiting"
        and waiting["byNode"].get("reply", {}).get("status") == "waiting"
        and "Read the customer's message" in str(review.get("draft") or review.get("proposal") or ""),
        {"run": waiting.get("status"), "review": {k: review.get(k) for k in ("title", "status", "draft", "proposal")}},
    )
    check(
        "3 the review holds the plan only, not the model's messages",
        "history" not in str(review) and "Draft a reply" not in str(review.get("draft") or ""),
        str(review)[:600],
    )
    other = api.post(f"/reviews/{run}/decision", json={"decision": "approved"}, headers=SECURITY)
    check("4 a reviewer of another team may not decide it (403 or 404)", other.status_code in (403, 404), other.text[:200])
    approved = api.post(f"/reviews/{run}/decision", json={"decision": "approved"}, headers=OPS)
    done = until(api, run, ENDED)
    out = done["byNode"].get("reply") or {}
    check(
        "5 approved, the step goes on with the plan kept and the run ends done",
        approved.status_code == 200 and done.get("outcome") == "done" and out.get("port") == "ok"
        and "approved plan" in str(out.get("output")),
        {"decide": approved.status_code, "status": done.get("status"), "outcome": done.get("outcome"), "step": out},
    )

    second = start(api, "uc955_dispute")
    until(api, second, ("waiting", *ENDED))
    why = "The reply must not promise a refund."
    rejected = api.post(f"/reviews/{second}/decision", json={"decision": "rejected", "reason": why}, headers=OPS)
    ended = until(api, second, ENDED)
    failed = ended["byNode"].get("reply") or {}
    check(
        "6 rejected, the step takes its error port with the reason",
        rejected.status_code == 200 and ended.get("outcome") == "failed" and why in str(failed.get("output")),
        {"decide": rejected.status_code, "outcome": ended.get("outcome"), "step": failed},
    )
    check(
        "7 a step is asked once per plan: one attempt, never retried",
        all(int(s.get("attempt") or 1) == 1 for s in (out, failed)),
        {"approved": out.get("attempt"), "rejected": failed.get("attempt")},
    )

finish()
# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
