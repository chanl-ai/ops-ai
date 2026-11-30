# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-252 a builder archives a workflow and restores it, api layer: docs/usecases/workflows/archive-and-restore-a-workflow/page.md.

A real worker runs the workflow once; archiving it refuses every new start, live or test, and takes it off both
workflow lists while its run is kept; restoring it brings back the live version as it was. No model call is made."""

from __future__ import annotations

from __future__ import annotations

import secrets
from typing import Any

from usecase_harness import check, client, data, finish, scratch, until

WF = f"old_intake_{secrets.token_hex(3)}"
DEFINITION = {
    "schemaVersion": 2,
    "id": WF,
    "name": "Old intake",
    "nodes": [
        {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "name": "Request"},
        {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "name": "Done", "parameters": {"outcome": "done"}},
    ],
    "connections": [{"from": {"node": "start", "port": "payload"}, "to": {"node": "done", "port": "in"}}],
}


def ids(page: dict[str, Any], key: str) -> list[str]:
    return [str(w[key]) for w in page.get("data") or []]


with scratch() as run, client("agents", "builder", run) as api:

    def start(key: str, mode: str = "live"):
        return api.post("/v1/runs", json={"workflowId": WF, "mode": mode, "input": {}, "runKey": f"{WF}-{key}"})

    created = api.post("/v1/workflows/definitions", json={"definition": DEFINITION})
    live = api.post(f"/v1/workflows/definitions/{WF}/publish-requests", json={"note": "First release"})
    check(
        "0 the workflow saves and goes live",
        created.status_code == 201 and (data(live) or {}).get("status") == "approved",
        created.text[:300],
    )
    run_id = str((data(start("a")) or {}).get("runId"))
    ran = until(lambda: (r := data(api.get(f"/v1/runs/{run_id}")) or {}).get("status") == "succeeded" and r)
    check("1 it runs once", bool(ran), run_id)

    archived = data(api.post(f"/v1/workflows/definitions/{WF}/archive")) or {}
    refused = [start(m, m) for m in ("live", "test")]
    codes = [(r.status_code, r.json().get("error", {}).get("code")) for r in refused]
    check(
        "2 archived, it starts no run, live or test",
        bool(archived.get("archivedAt")) and codes == [(409, "workflow_archived")] * 3,
        {"archivedAt": archived.get("archivedAt"), "codes": codes},
    )
    defs = data(api.get("/v1/workflows/definitions")) or {}
    shown = data(api.get("/v1/workflows/definitions?status=archived")) or {}
    kept = data(api.get(f"/v1/runs/{run_id}")) or {}
    check(
        "3 it leaves the list unless archived ones are asked for, and its run is kept",
        WF not in ids(defs, "workflowId") and WF in ids(shown, "workflowId") and kept.get("id") == run_id,
        {"archived": ids(shown, "workflowId"), "run": kept.get("status")},
    )

    restored = data(api.post(f"/v1/workflows/definitions/{WF}/restore")) or {}
    again = start("b")
    check(
        "4 restored, it serves its live version again and starts runs",
        restored.get("archivedAt") is None and restored.get("liveVersion") == 1 and again.status_code == 202,
        {"restored": {k: restored.get(k) for k in ("archivedAt", "liveVersion")}, "start": again.status_code},
    )
    api.post(f"/v1/workflows/definitions/{WF}/archive")

finish()
