# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-400 fork, wait and fan out in a workflow, api layer: docs/usecases/workflows/fork-wait-and-fan-out-in-a-workflow/page.md,
checks 1 to 14. A builder publishes workflows that fork into two checks and join them, wait for a time or a date, remind
a person about a review nobody decided, and start one child run per item of a list. The stack's own worker runs them.
What a user sees is checked: each run's steps and outcome, the reminders in Activity, the children in the parent's team.
No model is called."""

from __future__ import annotations

import secrets
import time
from typing import Any

from usecase_harness import check, client, data, every_page, finish, scratch, until

TAG = secrets.token_hex(3)
SET = "type: ops.data.set, typeVersion: 1"
JOIN = "type: ops.flow.join, typeVersion: 1, name: Join"
PLAIN = f"{SET}, name: Meet, parameters: {{values: {{met: true}}}}"


def two_checks(wid: str, meet: str) -> str:
    return f"""
schemaVersion: 2
id: {wid}
name: Two checks then one decision
nodes:
  - {{id: start, type: ops.trigger.request, typeVersion: 1, name: Request}}
  - {{id: fields, {SET}, name: Fields, parameters: {{values: {{amount: "$.input.amount"}}}}}}
  - {{id: limits, {SET}, name: Check limits, parameters: {{values: {{withinLimit: true}}}}}}
  - id: sanctions
    type: ops.flow.if
    typeVersion: 1
    name: Screen the payee?
    parameters: {{conditions: [{{left: "$.input.screen", op: eq, right: true}}]}}
  - {{id: screen, {SET}, name: Screen, parameters: {{values: {{listed: false}}}}}}
  - {{id: screened, {SET}, name: Screened, parameters: {{values: {{clear: true}}}}}}
  - {{id: meet, {meet}}}
  - {{id: decide, {SET}, name: Decide, parameters: {{values: {{both: "$.nodes.meet.out"}}}}}}
  - {{id: done, type: ops.flow.end, typeVersion: 1, name: Done, parameters: {{outcome: decided}}}}
connections:
  - {{from: {{node: start, port: payload}}, to: {{node: fields, port: in}}}}
  - {{from: {{node: fields, port: out}}, to: {{node: limits, port: in}}}}
  - {{from: {{node: fields, port: out}}, to: {{node: sanctions, port: in}}}}
  - {{from: {{node: sanctions, port: "true"}}, to: {{node: screen, port: in}}}}
  - {{from: {{node: sanctions, port: "false"}}, to: {{node: meet, port: in}}}}
  - {{from: {{node: screen, port: out}}, to: {{node: screened, port: in}}}}
  - {{from: {{node: screened, port: out}}, to: {{node: meet, port: in}}}}
  - {{from: {{node: limits, port: out}}, to: {{node: meet, port: in}}}}
  - {{from: {{node: meet, port: out}}, to: {{node: decide, port: in}}}}
  - {{from: {{node: decide, port: out}}, to: {{node: done, port: in}}}}
"""


def pause_for(wid: str) -> str:
    return f"""
schemaVersion: 2
id: {wid}
name: Pause two seconds
nodes:
  - {{id: start, type: ops.trigger.request, typeVersion: 1, name: Start}}
  - {{id: pause, type: ops.flow.wait, typeVersion: 1, name: Pause, parameters: {{seconds: 2}}}}
  - {{id: done, type: ops.flow.end, typeVersion: 1, name: Done, parameters: {{outcome: done}}}}
connections:
  - {{from: {{node: start, port: payload}}, to: {{node: pause, port: in}}}}
  - {{from: {{node: pause, port: out}}, to: {{node: done, port: in}}}}
"""


def due_for(wid: str) -> str:
    return f"""
schemaVersion: 2
id: {wid}
name: Wait for the response date
nodes:
  - {{id: start, type: ops.trigger.request, typeVersion: 1, name: Levy}}
  - id: due
    type: ops.flow.wait
    typeVersion: 1
    name: Until the response date
    parameters: {{mode: until, until: "$.input.respondBy"}}
  - {{id: done, type: ops.flow.end, typeVersion: 1, name: Due, parameters: {{outcome: due}}}}
  - {{id: bad, type: ops.flow.end, typeVersion: 1, name: Not a date, parameters: {{outcome: not_a_date}}}}
connections:
  - {{from: {{node: start, port: payload}}, to: {{node: due, port: in}}}}
  - {{from: {{node: due, port: out}}, to: {{node: done, port: in}}}}
  - {{from: {{node: due, port: error}}, to: {{node: bad, port: in}}}}
"""


def remind_for(wid: str) -> str:
    return f"""
schemaVersion: 2
id: {wid}
name: Check the levy, reminded
nodes:
  - {{id: start, type: ops.trigger.request, typeVersion: 1, name: Levy}}
  - id: check
    type: ops.flow.humanReview
    typeVersion: 1
    name: Check the levy
    parameters: {{title: Check the levy {TAG}, remindEveryHours: 0.0006}}
  - {{id: approved, type: ops.flow.end, typeVersion: 1, name: Approved, parameters: {{outcome: approved}}}}
  - {{id: rejected, type: ops.flow.end, typeVersion: 1, name: Rejected, parameters: {{outcome: rejected}}}}
connections:
  - {{from: {{node: start, port: payload}}, to: {{node: check, port: in}}}}
  - {{from: {{node: check, port: approve}}, to: {{node: approved, port: in}}}}
  - {{from: {{node: check, port: reject}}, to: {{node: rejected, port: in}}}}
"""


def node(id_: str, type_: str, name: str, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": id_, "type": type_, "typeVersion": 1, "name": name, "parameters": parameters or {}}


def wire(a: str, port: str, b: str) -> dict[str, Any]:
    return {"from": {"node": a, "port": port}, "to": {"node": b, "port": "in"}}


CHILD, INTAKE = f"levy_case_{TAG}", f"levy_intake_{TAG}"
PERSONS = [{"name": "Ana Silva"}, {"name": "Bo Chen"}, {"name": "Cy Okafor"}]


def intake(start: dict[str, Any], wid: str = INTAKE) -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "id": wid,
        "name": f"Levy intake {TAG}",
        "nodes": [
            node("in", "ops.trigger.request", "Request"),
            node("open", "ops.action.workflow", "Open a case per person", start),
            node("done", "ops.flow.end", "Cases opened", {"outcome": "cases_opened"}),
            node("failed", "ops.flow.end", "Not opened", {"outcome": "not_opened"}),
        ],
        "connections": [wire("in", "payload", "open"), wire("open", "started", "done"), wire("open", "error", "failed")],
    }


CASE = {
    "schemaVersion": 2,
    "id": CHILD,
    "name": f"Levy case {TAG}",
    "nodes": [node("in", "ops.trigger.request", "Request"), node("done", "ops.flow.end", "Open", {"outcome": "open"})],
    "connections": [wire("in", "payload", "done")],
}
PER_PERSON = {"workflow": CHILD, "forEach": "$.input.persons", "input": {"name": "$.item.name", "position": "$.index", "notice": "$.input.notice"}}

with scratch() as run, client("agents", "builder", run) as builder, client("agents", "approver", run) as approver:

    def publish(body: dict[str, Any], wid: str) -> bool:
        saved = builder.post("/v1/workflows/definitions", json=body)
        live = builder.post(f"/v1/workflows/definitions/{wid}/publish-requests", json={}) if saved.status_code == 201 else None
        return saved.status_code == 201 and live is not None and (data(live) or {}).get("status") == "approved"

    def start(workflow: str, payload: dict[str, Any], mode: str = "live") -> str:
        return str((data(builder.post("/v1/runs", json={"workflowId": workflow, "input": payload, "mode": mode})) or {}).get("runId"))

    def read(run_id: str) -> dict[str, Any]:
        return data(builder.get(f"/v1/runs/{run_id}")) or {}

    def ended(run_id: str, timeout: float = 30) -> dict[str, Any]:
        return until(lambda: (r := read(run_id)).get("status") in ("succeeded", "failed", "cancelled") and r, timeout) or {}

    def steps_of(r: dict[str, Any], node_id: str) -> list[dict[str, Any]]:
        return [s for s in r.get("steps") or [] if s.get("nodeId") == node_id]

    join_id, plain_id, pause_id, due_id, remind_id = (f"{n}_{TAG}" for n in ("two_checks", "two_checks_plain", "pause", "due", "remind"))
    joined_yaml = builder.post("/v1/workflows/definitions", json={"yaml": two_checks(join_id, JOIN)})
    went_live = builder.post(f"/v1/workflows/definitions/{join_id}/publish-requests", json={})
    check(
        "1 a workflow whose branches meet at a Join saves with no warning and goes live",
        joined_yaml.status_code == 201 and (data(joined_yaml) or {}).get("warnings") == [] and (data(went_live) or {}).get("status") == "approved",
        joined_yaml.text[:300],
    )

    first = ended(start(join_id, {"amount": 900, "screen": True}))
    [decide] = steps_of(first, "decide") or [{}]
    both = (decide.get("output") or {}).get("both") or {}
    check(
        "2 both branches reach the Join; the step after it runs once with each branch by the step it came from",
        first.get("status") == "succeeded" and len(steps_of(first, "decide")) == 1 and both.get("limits") == {"withinLimit": True} and both.get("screened") == {"clear": True},
        {"status": first.get("status"), "both": both},
    )

    second = ended(start(join_id, {"amount": 50, "screen": False}))
    [decide2] = steps_of(second, "decide") or [{}]
    both2 = (decide2.get("output") or {}).get("both") or {}
    check(
        "3 the If skips the longer branch: its last step is null, and the Join and the step after it run once",
        second.get("status") == "succeeded" and len(steps_of(second, "meet")) == 1 and len(steps_of(second, "decide")) == 1 and both2.get("limits") == {"withinLimit": True} and both2.get("screened", "absent") is None,
        {"status": second.get("status"), "both": both2},
    )

    plain = builder.post("/v1/workflows/definitions", json={"yaml": two_checks(plain_id, PLAIN)})
    warned = [w for w in (data(plain) or {}).get("warnings") or [] if w.get("node") == "meet"]
    check(
        "4 the same fork meeting at a plain step saves, with a warning that it runs once per branch",
        plain.status_code == 201 and len(warned) == 1 and "once per branch" in warned[0]["message"],
        plain.text[:300],
    )

    ready = [publish({"yaml": y}, w) for y, w in ((pause_for(pause_id), pause_id), (due_for(due_id), due_id), (remind_for(remind_id), remind_id))]
    check("5 the wait workflows save and go live", all(ready), ready)

    began = time.monotonic()
    paused = start(pause_id, {})
    waiting = until(lambda: read(paused).get("status") == "waiting", 10)
    after_pause = ended(paused)
    took = time.monotonic() - began
    check(
        "6 a two-second Wait reads waiting, then goes on by out once the time has passed",
        bool(waiting) and after_pause.get("outcome") == "done" and took >= 2,
        {"waiting": bool(waiting), "outcome": after_pause.get("outcome"), "seconds": round(took, 1)},
    )

    past = ended(start(due_id, {"respondBy": "2020-01-31"}), 15)
    junk = ended(start(due_id, {"respondBy": "next Friday"}), 15)
    [due_step] = steps_of(junk, "due") or [{}]
    check(
        "7 a past date goes on at once; a value that is not a date leaves by error, naming it",
        past.get("outcome") == "due" and junk.get("outcome") == "not_a_date" and (due_step.get("output") or {}).get("value") == "next Friday",
        {"past": past.get("outcome"), "junk": junk.get("outcome"), "step": due_step.get("output")},
    )

    def reminders(run_id: str) -> list[dict[str, Any]]:
        rows = data(builder.get("/v1/activity", params={"kind": "reminder", "pageSize": 100})) or {}
        return [r for r in rows.get("data") or rows.get("rows") or [] if (r.get("ref") or {}).get("id") == run_id]

    waiting_review = start(remind_id, {})
    two = until(lambda: len(rows := reminders(waiting_review)) >= 2 and rows, 40) or []
    check(
        "8 a review left waiting is reminded and listed in Activity, and keeps waiting",
        len(two) >= 2 and read(waiting_review).get("status") == "waiting" and all(r.get("status") == "waiting" for r in two),
        {"reminders": [(r.get("title"), r.get("status")) for r in two], "run": read(waiting_review).get("status")},
    )
    decided = approver.post(f"/reviews/{waiting_review}/decision", json={"decision": "approve"})
    after_review = ended(waiting_review, 15)
    count = len(reminders(waiting_review))
    time.sleep(4)
    check(
        "9 once the review is decided no reminder follows",
        decided.status_code == 200 and after_review.get("outcome") == "approved" and len(reminders(waiting_review)) == count,
        {"decision": decided.status_code, "outcome": after_review.get("outcome"), "before": count, "after": len(reminders(waiting_review))},
    )

    fanned = publish({"definition": CASE}, CHILD) and publish({"definition": intake(PER_PERSON)}, INTAKE)
    check("10 the case workflow and the intake that starts one per person go live", fanned, fanned)
    parent_id = start(INTAKE, {"notice": f"N-{TAG}", "persons": PERSONS})
    parent = ended(parent_id, 60)
    children_of = lambda: sorted(  # noqa: E731
        (r for r in every_page(builder, "/v1/runs", workflowId=CHILD, pageSize=50)), key=lambda r: r["input"]["position"]
    )
    until(lambda: sum(r["status"] == "succeeded" for r in children_of()) >= 3, 30)
    children = children_of()
    check(
        "11 the intake succeeds and three live children start in its team, created by its run, in order, none twice",
        parent.get("status") == "succeeded"
        and [c["input"] for c in children] == [{"name": p["name"], "position": i, "notice": f"N-{TAG}"} for i, p in enumerate(PERSONS)]
        and {(c["mode"], c["createdBy"], c["status"]) for c in children} == {("live", f"run:{parent_id}", "succeeded")},
        [(c["mode"], c["createdBy"], c["status"]) for c in children],
    )
    [open_step] = steps_of(parent, "open") or [{}]
    listed = [r["runId"] for r in ((open_step.get("output") or {}).get("runs") or [])]
    check("12 the Start workflow step lists the children in order", listed == [c["id"] for c in children], open_step)

    trial = ended(start(INTAKE, {"notice": "T", "persons": PERSONS[:1]}, mode="test"), 60)
    test_children = [r for r in every_page(builder, "/v1/runs", workflowId=CHILD, pageSize=50) if r["createdBy"] == f"run:{trial.get('id')}"]
    check("13 a test run's children are test runs", trial.get("status") == "succeeded" and [c["mode"] for c in test_children] == ["test"], (trial.get("status"), test_children))

    stray = builder.post("/v1/workflows/definitions", json={"definition": intake({"workflow": CHILD, "input": {"name": "$.item.name"}}, f"{INTAKE}_stray")})
    check("14 a step reading $.item with no For each is refused by its checks", stray.status_code >= 400 and "item_outside_loop" in stray.text, stray.text[:300])

    # Runs pin their versions, so a workflow cannot be deleted; archiving takes each out of every list.
    for wid in (join_id, plain_id, pause_id, due_id, remind_id, INTAKE, CHILD):
        builder.post(f"/v1/workflows/definitions/{wid}/archive")

finish()
