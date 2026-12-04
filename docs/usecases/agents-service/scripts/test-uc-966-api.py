"""uc-966, api layer: docs/usecases/workflows/an-agent-step-holds-a-write-for-approval.md. A workflow's agent step calls a
bank write that needs approval: the run waits and the write shows in the reviewer's Human Tasks; the asker cannot
approve it; the reviewer does and the run ends with the write applied; a rejected write ends the run with the reason and
never reaches the bank. Platform sign-in, a workflow worker, the fake model's `call <tool> {json}` convention."""

from __future__ import annotations

import json
from typing import Any

import httpx
from agent_step_stack import ACCOUNT, agent_step_stack, holds
from ai_steps_stack import definition
from usecase_harness import check, data, finish, sse, until

ENDED = ("succeeded", "failed", "cancelled")


def run_detail(api: httpx.Client, run: str, who: dict[str, str]) -> dict[str, Any]:
    detail = data(api.get(f"/v1/runs/{run}", headers=who)) or {}
    return detail | {"byNode": {s.get("nodeId"): s for s in detail.get("steps") or []}}


def digest(detail: dict[str, Any]) -> dict[str, Any]:
    step = detail.get("byNode", {}).get("freeze") or {}
    return {"run": detail.get("status"), "outcome": detail.get("outcome"), "port": step.get("port"), "output": str(step.get("output"))[:300]}


with agent_step_stack("uc966") as s:
    builder, approver = s.who["builder"], s.who["approver"]
    call = f"Freeze the disputed account {ACCOUNT}."

    # The same agent and write in a chat stop on an approval card, so the held write below is the step's doing.
    thread = data(s.api.post("/chat/threads", json={"agentId": s.agent, "kbIds": []}, headers=builder))["id"]
    chat = s.api.post(f"/chat/threads/{thread}/messages", json={"content": call}, headers={**builder, "Accept": "text/event-stream"})
    card = next((e["widget"] for e in sse(chat.text) if e.get("type") == "widget" and e["widget"]["kind"] == "approval"), None)
    check("1 in a chat the agent's write stops on an approval card", card is not None and not holds(s.bank), card)

    step = {
        "id": "freeze",
        "type": "ops.ai.agent",
        "typeVersion": 1,
        "name": "Freeze the account",
        "parameters": {"agent": s.agent, "prompt": "Freeze the disputed account.", "input": {"account": "$.input.account"}},
    }
    wires = [("start", "payload", "freeze"), ("freeze", "ok", "end_frozen"), ("freeze", "error", "end_stopped")]
    saved = s.api.post("/v1/workflows/definitions", json={"definition": definition("uc966_freeze", [step], wires)}, headers=builder)
    asked = s.api.post("/v1/workflows/definitions/uc966_freeze/publish-requests", json={}, headers=builder)
    live = (data(asked) or {}).get("status")
    if live == "pending":
        live = (data(s.api.post(f"/v1/publish-requests/{data(asked)['id']}/decision", json={"decision": "approved"}, headers=approver)) or {}).get("status")
    check("2 the builder saves and publishes a workflow with the agent step", saved.status_code in (200, 201) and live == "approved", (saved.text[:200], asked.text[:200], live))

    def start() -> str:
        body = {"workflowId": "uc966_freeze", "mode": "live", "input": {"account": ACCOUNT}}
        return str(data(s.api.post("/v1/runs", json=body, headers=builder))["runId"])

    def queue(run: str) -> list[dict[str, Any]]:
        # Only the review of this run: the chat above left a held write of its own in the same queue.
        rows = (data(s.api.get("/reviews", params={"view": "open", "pageSize": 50}, headers=approver)) or {}).get("data") or []
        return [r for r in rows if run in json.dumps(r)]

    first = start()
    waiting = until(lambda: (d := run_detail(s.api, first, builder)).get("status") in ("waiting", *ENDED) and d, timeout=90) or {}
    check(
        "3 the run waits at the agent step and no hold has reached the bank",
        waiting.get("status") == "waiting" and not holds(s.bank),
        digest(waiting) | {"holds": len(holds(s.bank))},
    )
    held = until(lambda: queue(first), timeout=15) or []
    task = held[0] if held else {}
    check("4 the write is in the reviewer's Human Tasks, waiting", len(held) == 1 and task.get("status") in ("pending", "in_review", "waiting"), {"found": len(held), "status": task.get("status")})

    refused = s.api.post(f"/reviews/{task.get('id')}/decision", json={"decision": "approved"}, headers=builder)
    check("5 the person who started the run may not approve its write (403)", refused.status_code == 403 and not holds(s.bank), (refused.status_code, refused.text[:200]))

    token = s.accounts.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers=approver).json()["data"]["token"]
    approved = s.api.post(f"/reviews/{task.get('id')}/decision", json={"decision": "approved", "stepUpToken": token}, headers=approver)
    done = until(lambda: (d := run_detail(s.api, first, builder)).get("status") in ENDED and d, timeout=90) or {}
    check(
        "6 the reviewer approves and the run ends with the write applied once",
        approved.status_code == 200 and done.get("outcome") == "frozen" and len(holds(s.bank)) == 1,
        digest(done) | {"decide": approved.status_code, "holds": len(holds(s.bank))},
    )

    second = start()
    until(lambda: run_detail(s.api, second, builder).get("status") in ("waiting", *ENDED), timeout=90)
    again = until(lambda: queue(second), timeout=15) or []
    why = "The account is under review, do not freeze it."
    token = s.accounts.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers=approver).json()["data"]["token"]
    rejected = s.api.post(f"/reviews/{again[0].get('id') if again else 'none'}/decision", json={"decision": "rejected", "reason": why, "stepUpToken": token}, headers=approver)
    ended = until(lambda: (d := run_detail(s.api, second, builder)).get("status") in ENDED and d, timeout=90) or {}
    check(
        "7 a rejected write stops the run with the reviewer's reason and never reaches the bank",
        rejected.status_code == 200 and ended.get("outcome") == "stopped" and why in json.dumps(ended) and len(holds(s.bank)) == 1,
        digest(ended) | {"decide": rejected.status_code, "holds": len(holds(s.bank))},
    )

finish()
