"""uc-968 a failed run continues on the fixed workflow version, api layer:
docs/usecases/agents-service/a-failed-run-continues-on-the-fixed-version.md.

Version 1 sends refunds over 100 to a Failed end; version 2 raises the limit to 1,000. A run of 250 fails on version 1
and, sent on to the live version, ends Approved on version 2 without its earlier steps running again.

Step 3 is the non-vacuous check: with the move onto the live version removed from the run's update (`**moved` in
RunStore.retry, packages/ops_engine/src/ops_engine/store/runs.py), the run stays on version 1 and fails again."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
from usecase_harness import TEAM, agents, check, data, engine_worker, finish, until


def node(nid: str, kind: str, **params: Any) -> dict[str, Any]:
    return {"id": nid, "type": kind, "typeVersion": 1, "name": nid.capitalize(), "parameters": params}


def definition(wid: str, limit: int) -> dict[str, Any]:
    """Refunds up to `limit` are approved; larger ones end at a Failed end."""
    rule = [{"left": "$.nodes.fields.out.amount", "op": "gt", "right": limit}]
    nodes = [
        node("start", "ops.trigger.request"),
        node("fields", "ops.data.set", values={"amount": "$.input.amount"}),
        node("big", "ops.flow.if", conditions=rule),
        node("approved", "ops.flow.end", outcome="approved"),
        node("failed", "ops.flow.end", outcome="over_limit", result="failed"),
    ]
    wires = [("start", "payload", "fields"), ("fields", "out", "big"), ("big", "false", "approved")]
    wires += [("big", "true", "failed")]
    return {
        "schemaVersion": 2,
        "id": wid,
        "name": "Refund limit (uc-968)",
        "nodes": nodes,
        "connections": [{"from": {"node": f, "port": p}, "to": {"node": t, "port": "in"}} for f, p, t in wires],
    }


def go_live(api: httpx.Client, wid: str, limit: int) -> dict[str, Any]:
    api.post("/v1/workflows/definitions", json={"definition": definition(wid, limit)}, headers=TEAM)
    return data(api.post(f"/v1/workflows/definitions/{wid}/publish-requests", json={}, headers=TEAM)) or {}


def ended(api: httpx.Client, run_id: str, *wanted: str) -> Callable[[], dict[str, Any] | None]:
    def probe() -> dict[str, Any] | None:
        r = data(api.get(f"/v1/runs/{run_id}", headers=TEAM)) or {}
        return r if r.get("status") in wanted else None

    return probe


def attempts(run: dict[str, Any], nid: str) -> int:
    return sum(len(s.get("attempts") or [s]) for s in run.get("steps", []) if s.get("nodeId") == nid)


# The agents service and the workflow worker start here on their own database, so the script needs no running stack.
with agents() as api, engine_worker("uc968"):
    wid = "uc968_refund_limit"
    first = go_live(api, wid, 100)
    check("setup version 1 goes live", first.get("status") == "approved", first)

    # 1. A refund of 250 is over version 1's limit: the run fails.
    run_id = str(data(api.post("/v1/runs", json={"workflowId": wid, "mode": "live", "input": {"amount": 250}}, headers=TEAM))["runId"])
    failed = until(ended(api, run_id, "failed", "succeeded"), 90) or {}
    check(
        "1 the run fails on version 1",
        failed.get("status") == "failed" and failed.get("version") == 1,
        {"status": failed.get("status"), "version": failed.get("version"), "outcome": failed.get("outcome")},
    )

    # 2. The builder raises the limit and publishes version 2.
    second = go_live(api, wid, 1000)
    check("2 the fixed workflow goes live as version 2", second.get("status") == "approved", second)

    # 3. Redrive onto the live version: the run continues on version 2 and is approved.
    moved = api.post(f"/v1/runs/{run_id}/redrive", json={"version": "live"}, headers=TEAM)
    done = until(ended(api, run_id, "succeeded", "failed"), 90) or {}
    check(
        "3 the run continues on version 2 and ends Approved",
        moved.status_code == 200
        and (done.get("status"), done.get("version"), done.get("outcome")) == ("succeeded", 2, "approved"),
        {"redrive": moved.status_code, "status": done.get("status"), "version": done.get("version")},
    )

    # 4. The step before the change ran once; the changed rule ran again on version 2.
    tries = {n: attempts(done, n) for n in ("fields", "big")}
    check("4 the unchanged step ran once and the changed rule ran again", tries == {"fields": 1, "big": 2}, tries)
finish()
