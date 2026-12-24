"""uc-950 a workflow stops on a value that never arrives, api layer: docs/usecases/agents-service/a-workflow-stops-on-a-value.md.

A prompt holding `{{ }}` text is flagged on save and cannot be published; an If that reads a field the run's input
lacks fails the run instead of taking the false way past the approval; a review that names its deciding role is
refused to a reviewer without that role and decided by one with it; a workflow whose agent step names an agent the
team has not published is refused at publish; one whose agent is paused is blocked in the preview and refused at
publish until the agent is resumed. No model is called."""

from __future__ import annotations

import secrets
from contextlib import ExitStack
from typing import Any

from usecase_harness import as_role, check, data, engine_worker, finish, people_stack, until

TAG = secrets.token_hex(3)
REQUEST = {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "name": "Invoice in"}


def templated() -> dict[str, Any]:
    agent = {
        "id": "agent",
        "type": "ops.ai.agent",
        "typeVersion": 1,
        "name": "Check invoice",
        "parameters": {"agent": "ag_ap", "prompt": "Look up invoice {{ $.input.invoiceId }}."},
    }
    done = {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "name": "Done", "parameters": {"outcome": "ok"}}
    failed = {"id": "failed", "type": "ops.flow.end", "typeVersion": 1, "name": "Failed", "parameters": {"outcome": "error"}}
    return {
        "schemaVersion": 2,
        "id": f"uc950_prompt_{TAG}",
        "name": f"Invoice prompt {TAG}",
        "nodes": [REQUEST, agent, done, failed],
        "connections": [
            {"from": {"node": "start", "port": "payload"}, "to": {"node": "agent", "port": "in"}},
            {"from": {"node": "agent", "port": "ok"}, "to": {"node": "done", "port": "in"}},
            {"from": {"node": "agent", "port": "error"}, "to": {"node": "failed", "port": "in"}},
        ],
    }


def approval() -> dict[str, Any]:
    rule = {"conditions": [{"left": "$.input.needsApproval", "op": "eq", "right": True}]}
    review = {"title": "Approve the invoice", "reviewerRole": "approver"}
    return {
        "schemaVersion": 2,
        "id": f"uc950_review_{TAG}",
        "name": f"Invoice approval {TAG}",
        "nodes": [
            REQUEST,
            {"id": "needs", "type": "ops.flow.if", "typeVersion": 1, "name": "Needs approval", "parameters": rule},
            {"id": "review", "type": "ops.flow.humanReview", "typeVersion": 1, "name": "Approve", "parameters": review},
            {"id": "paid", "type": "ops.flow.end", "typeVersion": 1, "name": "Paid", "parameters": {"outcome": "ok"}},
            {"id": "skip", "type": "ops.flow.end", "typeVersion": 1, "name": "No approval", "parameters": {"outcome": "ok"}},
        ],
        "connections": [
            {"from": {"node": "start", "port": "payload"}, "to": {"node": "needs", "port": "in"}},
            {"from": {"node": "needs", "port": "true"}, "to": {"node": "review", "port": "in"}},
            {"from": {"node": "needs", "port": "false"}, "to": {"node": "skip", "port": "in"}},
            {"from": {"node": "review", "port": "approve"}, "to": {"node": "paid", "port": "in"}},
            {"from": {"node": "review", "port": "reject"}, "to": {"node": "skip", "port": "in"}},
        ],
    }


with ExitStack() as stack:
    # Signed-in people with their seeded roles: a dev-header caller holds no role and passes every role rule.
    accounts, api = stack.enter_context(people_stack())
    TEAM, PRIYA, MAYA = (as_role(accounts, r, "team_ops") for r in ("builder", "admin", "approver"))

    def run_of(run_id: str) -> dict[str, Any]:
        return data(api.get(f"/v1/runs/{run_id}", headers=TEAM)) or {}

    def start(wf: str, payload: dict[str, Any]) -> str:
        return str((data(api.post("/v1/runs", json={"workflowId": wf, "input": payload}, headers=TEAM)) or {}).get("runId"))

    prompt = templated()
    plain = templated()
    plain["nodes"][1]["parameters"]["prompt"] = "Look up the invoice."
    made = api.post("/v1/workflows/definitions", json={"definition": plain}, headers=TEAM)
    base = (data(api.get(f"/v1/workflows/definitions/{prompt['id']}", headers=TEAM)) or {}).get("saveBase") or {}
    body = {"definition": prompt, "baseVersion": base.get("version"), "baseDigest": base.get("digest")}
    saved = api.put(f"/v1/workflows/definitions/{prompt['id']}/working-copy", json=body, headers=TEAM)
    copy = (data(saved) or {}).get("workingCopy") or {}
    flagged = [c for c in copy.get("checks") or [] if c.get("node") == "agent" and "Use a field" in str(c.get("message"))]
    after = (data(saved) or {}).get("saveBase") or {}
    ask = {"baseVersion": after.get("version"), "baseDigest": after.get("digest"), "note": "publish"}
    live = api.post(f"/v1/workflows/definitions/{prompt['id']}/publish-requests", json=ask, headers=TEAM)
    check(
        "1 a prompt holding {{ }} text is flagged on save, pointing at Use a field, and is not published",
        made.status_code == 201 and saved.status_code == 200 and bool(flagged) and live.status_code >= 400,
        {"made": [made.status_code, made.text[:300]], "saved": saved.status_code, "checks": copy.get("checks"), "publish": [live.status_code, live.text[:300]]},
    )

    wf = approval()
    api.post("/v1/workflows/definitions", json={"definition": wf}, headers=TEAM)
    published = api.post(f"/v1/workflows/definitions/{wf['id']}/publish-requests", json={}, headers=TEAM)
    stack.enter_context(engine_worker("uc950"))
    missing = start(wf["id"], {"invoiceId": "INV-2207"})
    ended = until(lambda: (r := run_of(missing)).get("status") in ("succeeded", "failed") and r, 60) or {}
    check(
        "2 an If reading a field the run lacks fails the run and names the field, instead of skipping the approval",
        published.status_code == 201 and ended.get("status") == "failed" and "needsApproval" in str(ended),
        {"publish": published.status_code, "run": {k: ended.get(k) for k in ("status", "error", "outcome")}},
    )

    asked = start(wf["id"], {"invoiceId": "INV-2208", "needsApproval": True})
    waiting = until(lambda: run_of(asked).get("status") == "waiting", 60)
    # Priya is the team's Admin, so she may decide reviews, but she does not hold the approver role the step names.
    refused = api.post(f"/reviews/{asked}/decision", json={"decision": "approved"}, headers=PRIYA)
    decided = api.post(f"/reviews/{asked}/decision", json={"decision": "approved"}, headers=MAYA)
    done = until(lambda: (r := run_of(asked)).get("status") in ("succeeded", "failed") and r, 60) or {}
    check(
        "3 a review naming the approver role is refused to the team Admin and decided by the approver",
        bool(waiting)
        and refused.status_code == 403
        and "role_required" in refused.text
        and decided.status_code == 200
        and done.get("status") == "succeeded",
        {"refused": [refused.status_code, refused.text[:200]], "decided": [decided.status_code, decided.text[:200]],
         "run": done.get("status")},
    )

    def publish_running(agent_id: str, name: str) -> Any:
        d = templated()
        d["id"], d["name"] = f"uc950_{name}_{TAG}", f"Invoice check {name} {TAG}"
        d["nodes"][1]["parameters"] = {"agent": agent_id, "prompt": "Look up the invoice."}
        api.post("/v1/workflows/definitions", json={"definition": d}, headers=TEAM)
        return api.post(f"/v1/workflows/definitions/{d['id']}/publish-requests", json={}, headers=TEAM)

    def refused_at_agent(r: Any) -> bool:
        error = (r.json() or {}).get("error") or {}
        return r.status_code == 422 and error.get("code") == "agent_not_available" and error["details"]["node"] == "agent"

    agent = data(api.post("/v1/agents", json={"name": f"Invoice checker {TAG}", "role": "Checks invoices"}, headers=TEAM)) or {}
    unknown = publish_running(f"ag_nobody_{TAG}", "unknown")
    draft = publish_running(str(agent.get("id")), "draft")
    going = api.post(
        f"/v1/agents/{agent.get('id')}/publish-requests", json={"version": agent.get("version"), "note": "go"}, headers=TEAM
    )
    usable = publish_running(str(agent.get("id")), "live")
    check(
        "4 an agent step naming an unknown or unpublished agent is refused at publish, and publishes once it is live",
        refused_at_agent(unknown) and refused_at_agent(draft) and going.status_code == 201 and usable.status_code == 201,
        {"unknown": [unknown.status_code, unknown.text[:300]], "draft": [draft.status_code, draft.text[:300]],
         "agent": [going.status_code, going.text[:300]], "live": [usable.status_code, usable.text[:300]]},
    )

    paused = api.post(f"/v1/agents/{agent.get('id')}/paused", json={"paused": True}, headers=TEAM)
    held = templated()
    held["id"], held["name"] = f"uc950_paused_{TAG}", f"Invoice check paused {TAG}"
    held["nodes"][1]["parameters"] = {"agent": agent.get("id"), "prompt": "Look up the invoice."}
    api.post("/v1/workflows/definitions", json={"definition": held}, headers=TEAM)
    preview = data(api.get(f"/v1/workflows/definitions/{held['id']}/publish-preview", headers=TEAM)) or {}
    said = f"Invoice checker {TAG} is paused. Resume it to publish."
    blocked = [(b.get("code"), b.get("node"), b.get("level"), b.get("message")) for b in preview.get("blockers") or []]
    stopped = api.post(f"/v1/workflows/definitions/{held['id']}/publish-requests", json={}, headers=TEAM)
    error = (stopped.json() or {}).get("error") or {}
    check(
        "5 a workflow whose agent is paused is blocked in the preview on its step and refused at publish with 409",
        paused.status_code == 200
        and blocked == [("agent_paused", "agent", "error", said)]
        and "warnings" not in preview
        and stopped.status_code == 409
        and error.get("code") == "agent_paused"
        and (error.get("details") or {}).get("node") == "agent"
        and error.get("message") == said,
        {"paused": [paused.status_code, paused.text[:200]], "blockers": preview.get("blockers"),
         "warnings": preview.get("warnings"), "publish": [stopped.status_code, stopped.text[:300]]},
    )

finish()
