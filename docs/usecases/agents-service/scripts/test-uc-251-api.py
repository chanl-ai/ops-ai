"""uc-251 a case reads assembled, api layer: docs/usecases/agents-service/a-case-reads-assembled.md.

A real worker runs a fee dispute workflow (configuration below, nothing in code knows it): it opens a case of the
seeded `complaint` type and waits on a person to approve waiving the fee. The case page's one call says what the case
waits on, the drafted action, its typed fields and its links; once the task is approved on its own page, the fee is
waived and the case reads the action approved and the decision in its activity. An admin's own run waits for her click
all the same. No model call is made."""

from __future__ import annotations

from contextlib import ExitStack
from typing import Any

import httpx
from usecase_harness import (
    AGENTS_PORT,
    PLATFORM_INTERNAL_PORT,
    PLATFORM_PORT,
    TOOLS_PORT,
    agents,
    bearer,
    check,
    data,
    engine_worker,
    finish,
    platform,
    signed_in,
    tools,
    until,
)

# Platform sign-in, so each person carries their roles: a dev header caller holds every cell and would decide (and start
# runs that skip the wait for) its own write. James is a Builder, whose role lacks Approvals · decide; Priya is the team's
# Admin, whose role has it.
AUTH = {
    "OPS_AUTH_MODE": "platform",
    "OPS_PLATFORM_URL": f"http://127.0.0.1:{PLATFORM_PORT}",
    "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
}
JAMES, PRIYA = "j.richardson@harborpine.example", "p.shah@harborpine.example"
TEAM: dict[str, str] = {}

DEFINITION = """
schemaVersion: 2
id: uc251_fee_dispute
name: Fee dispute (uc-251)
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Dispute}
  - id: open
    type: ops.action.openCase
    typeVersion: 1
    name: Open a case
    parameters:
      subject: "Fee dispute from {$.input.customerName}"
      priority: high
      customerId: "$.input.customerId"
      customerName: "$.input.customerName"
      caseType: complaint
      fields: {amount: "$.input.amount", complaint: "$.input.complaint", category: fees}
  - id: review
    type: ops.flow.humanReview
    typeVersion: 1
    name: Approve waiving the fee
    parameters: {title: "Waive {$.input.amount} for {$.input.customerName}", approves: waive}
  - id: waive
    type: ops.action.tool
    typeVersion: 1
    name: Waive the fee
    parameters:
      operation: waive_fee
      approvedBy: review
      input: {cardAccount: "$.input.cardAccount", feeId: "$.input.feeId", amount: "$.input.amount"}
  - {id: done, type: ops.flow.end, typeVersion: 1, name: Waived, parameters: {outcome: waived}}
  - {id: declined, type: ops.flow.end, typeVersion: 1, name: Declined, parameters: {outcome: declined}}
  - id: failed
    type: ops.flow.end
    typeVersion: 1
    name: Could not finish
    parameters: {outcome: failed, result: failed}
connections:
  - {from: {node: start, port: payload}, to: {node: open, port: in}}
  - {from: {node: open, port: opened}, to: {node: review, port: in}}
  - {from: {node: open, port: error}, to: {node: failed, port: in}}
  - {from: {node: review, port: approve}, to: {node: waive, port: in}}
  - {from: {node: review, port: reject}, to: {node: declined, port: in}}
  - {from: {node: waive, port: ok}, to: {node: done, port: in}}
  - {from: {node: waive, port: refused}, to: {node: failed, port: in}}
  - {from: {node: waive, port: error}, to: {node: failed, port: in}}
"""
LETTER = "fil_" + "a1" * 16
DISPUTE: dict[str, Any] = {
    "customerId": "CUS-118842",
    "customerName": "Marcus Bell",
    "cardAccount": "CARD-4471",
    "feeId": "FEE-3901",
    # waive_fee's schema takes the amount as a number.
    "amount": 35,
    "complaint": "Charged a late fee after paying on time",
    "letter": {"fileId": LETTER, "name": "dispute-letter.pdf"},
}


def case_of(api: httpx.Client, run_id: str) -> dict[str, Any]:
    run = data(api.get(f"/v1/runs/{run_id}", headers=TEAM)) or {}
    opened = next((s for s in run.get("steps") or [] if s.get("nodeId") == "open"), {})
    case_id = (opened.get("output") or {}).get("caseId")
    return data(api.get(f"/v1/cases/{case_id}", headers=TEAM)) if case_id else {}


def settled(api: httpx.Client, run_id: str, *statuses: str) -> dict[str, Any]:
    """The run once it reads one of `statuses`; empty when it never does."""
    return until(lambda: (r := data(api.get(f"/v1/runs/{run_id}", headers=TEAM)) or {}).get("status") in statuses and r) or {}


def waives(run: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in run.get("steps") or [] if s.get("nodeId") == "waive"]


with ExitStack() as stack:
    people, _internal = stack.enter_context(platform())
    TEAM.update(bearer(signed_in(people, JAMES), "team_ops"))
    priya = bearer(signed_in(people, PRIYA), "team_ops")
    # tools-service on platform sign-in too, so it takes the acting-for tokens platform-service mints for the worker.
    stack.enter_context(tools({"OPS_AGENTS_URL": f"http://127.0.0.1:{AGENTS_PORT}"} | AUTH))
    api = stack.enter_context(agents(gateway_url=f"http://127.0.0.1:{TOOLS_PORT}", env=AUTH))
    created = api.post("/v1/workflows/definitions", json={"yaml": DEFINITION}, headers=TEAM)
    live = api.post("/v1/workflows/definitions/uc251_fee_dispute/publish-requests", json={}, headers=TEAM)
    check(
        "0 the fee dispute workflow saves and goes live",
        created.status_code == 201 and data(live)["status"] == "approved",
        created.text[:300],
    )
    stack.enter_context(engine_worker("uc251", {"OPS_GATEWAY_URL": f"http://127.0.0.1:{TOOLS_PORT}"} | AUTH))

    started = api.post(
        "/v1/runs", json={"workflowId": "uc251_fee_dispute", "input": DISPUTE, "runKey": "uc251-a"}, headers=TEAM
    )
    run_id = str(data(started)["runId"])
    waiting = settled(api, run_id, "waiting")
    case = case_of(api, run_id)
    fields = [(f["key"], f["display"]) for f in case.get("typedFields") or []]
    check(
        "1 the case shows its fields in the complaint type's order, the amount as money",
        fields == [("complaint", DISPUTE["complaint"]), ("category", "fees"), ("urgency", ""), ("amount", "35.00")]
        and (case.get("caseType") or {}).get("id") == "complaint",
        {"fields": fields, "type": case.get("caseType"), "waiting": bool(waiting)},
    )
    tasks, actions = case.get("waiting") or [], case.get("actions") or []
    check(
        "2 it says what it waits on, the drafted action and where to decide it",
        len(tasks) == 1
        and (case.get("nextAction") or {}).get("href") == tasks[0]["href"]
        and len(actions) == 1
        and actions[0]["status"] == "pending"
        and actions[0]["href"] == tasks[0]["href"],
        {"waiting": tasks, "actions": actions, "next": case.get("nextAction")},
    )
    links = case.get("links") or {}
    check(
        "3 it links the run that opened it, its workflow and the dispute letter",
        [r["id"] for r in links.get("runs") or []] == [run_id]
        and (case.get("workflow") or {}).get("name") == "Fee dispute (uc-251)"
        and any(f["fileId"] == LETTER and f["name"] == "dispute-letter.pdf" for f in links.get("files") or []),
        {"links": links, "workflow": case.get("workflow")},
    )

    review_id = tasks[0]["taskId"] if tasks else run_id
    # James, who started the run, has no Approvals · decide in his role, so he does not decide its write; Priya does.
    own = api.post(f"/reviews/{review_id}/decision", json={"decision": "approved", "reason": "uc-251"}, headers=TEAM)
    check("3a the person who started the run cannot approve its write (403)", own.status_code == 403, own.text[:200])
    decided = api.post(f"/reviews/{review_id}/decision", json={"decision": "approved", "reason": "uc-251"}, headers=priya)
    ended = settled(api, run_id, "succeeded", "failed")
    check(
        "4a Priya's approval waives the fee: the run ends waived",
        ended.get("status") == "succeeded" and ended.get("outcome") == "waived",
        {
            "status": ended.get("status"),
            "outcome": ended.get("outcome"),
            "waive": [s.get("output") for s in waives(ended)],
        },
    )
    # Read once the run has ended, so the action shows how the write ended and not the moment before it was sent.
    after = until(lambda: (c := case_of(api, run_id)) and not c.get("waiting") and c) or {}
    done = [a for a in after.get("actions") or [] if a["taskId"] == review_id]
    # The case tells its story as a feed of lines; the full list of one kind is the activity route below.
    lines = [line["text"] for line in (after.get("feed") or {}).get("lines") or []]
    check(
        "4 approved on its task page, the case reads the action approved and nothing waiting",
        decided.status_code == 200
        and after.get("waiting") == []
        and after.get("nextAction") is None
        and [a["status"] for a in done] == ["approved"],
        {"decision": decided.status_code, "actions": after.get("actions"), "waiting": after.get("waiting")},
    )
    listed = data(api.get(f"/v1/activity?case={after.get('id')}&kind=decision", headers=TEAM)) or {}
    check(
        "5 the decision is a line of the case's activity",
        (listed.get("pagination") or {}).get("total") == 1 and bool(lines),
        {"feed": lines[:5], "decisions": listed.get("pagination")},
    )

    # 6-7. Priya may approve her own requests, and a run she starts still waits for her click: nothing is approved for
    # her while nobody looks.
    started = api.post(
        "/v1/runs", json={"workflowId": "uc251_fee_dispute", "input": DISPUTE, "runKey": "uc251-b"}, headers=priya
    )
    her_run = str((data(started) or {}).get("runId"))
    held = settled(api, her_run, "waiting", "succeeded", "failed")
    check(
        "6 Priya's own run holds at its review and waives nothing before a click",
        held.get("status") == "waiting" and (held.get("waiting") or {}).get("node") == "review" and waives(held) == [],
        {"status": held.get("status"), "waiting": held.get("waiting"), "waive": waives(held)},
    )
    mine = api.post(f"/reviews/{her_run}/decision", json={"decision": "approved", "reason": "uc-251"}, headers=priya)
    hers = settled(api, her_run, "succeeded", "failed")
    check(
        "7 Priya approves it herself (200), and only then the fee is waived",
        mine.status_code == 200 and len(waives(hers)) == 1 and hers.get("outcome") == "waived",
        {"decision": mine.status_code, "outcome": hers.get("outcome"), "waive": [s.get("output") for s in waives(hers)]},
    )

finish()
