# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1010 a changed file in a watched folder starts a workflow run, api layer:
docs/usecases/agents-service/a-changed-file-in-a-watched.md.

The built-in SharePoint plugin runs in tools-service against its fake (as uc-779), files-service checks the watch,
and the workflow worker's Files changed collector reads the watch's events and writes them as a batch whose rows start
runs. Priya (admin) connects SharePoint, James (builder) watches the Policies Library and presses Check now; the
workflow is saved and published with the dev team header. No model is called.

Step 5 is the non-vacuous check: with the collector not started in the worker (ops_agents/api/worker.py,
collect_files_forever), no batch appears and step 5 fails with an empty batch list."""

from __future__ import annotations

import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import httpx
from fake_sharepoint_confluence import MIDSIZE_NAME, OVERSIZE_NAME, add_midsize, add_oversize, connect, document_systems
from usecase_harness import (
    PLATFORM_INTERNAL_PORT,
    TEAM,
    agents,
    bearer,
    check,
    data,
    engine_worker,
    files,
    finish,
    free_port,
    platform,
    tools,
    until,
)

PASSWORD = "northfield-demo"
SHAREPOINT = "opsai.sharepoint"
WID = "uc1010_policy_intake"


def signed_in(api: httpx.Client, email: str, team: str) -> dict[str, str]:
    token = data(api.post("/v1/auth/sign-in", json={"email": email, "password": PASSWORD}))["token"]
    return bearer({"token": token}, team)


def definition(watch: str) -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "id": WID,
        "name": "Read each policy (uc-1010)",
        "nodes": [
            {"id": "start", "type": "ops.trigger.files", "typeVersion": 1, "parameters": {"watch": watch}},
            {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "parameters": {}},
        ],
        "connections": [{"from": {"node": "start", "port": "payload"}, "to": {"node": "done", "port": "in"}}],
    }


with ExitStack() as stack:
    systems = stack.enter_context(document_systems())
    add_oversize(systems)
    g = systems.graph_ids
    api, _ = stack.enter_context(platform())
    platform_url = str(api.base_url).rstrip("/")
    gw = stack.enter_context(
        tools(
            {
                **systems.settings,
                "OPS_PLUGIN_PATHS": "[]",
                "OPS_CONSOLE_URL": "https://console.harborpine.test",
                "OPS_AUTH_MODE": "platform",
                "OPS_PLATFORM_URL": platform_url,
                "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
            }
        )
    )
    fs = stack.enter_context(files(Path(stack.enter_context(tempfile.TemporaryDirectory())), scanning="off", port=free_port()))
    # agents() starts kb() and its own files-service on the run's files port, so this one takes another.
    flows = stack.enter_context(agents())
    stack.enter_context(engine_worker("uc1010", {"OPS_FILES_URL": str(fs.base_url).rstrip("/")}))

    priya = signed_in(api, "p.shah@harborpine.example", "team_ops")
    sam = signed_in(api, "s.adeyemi@harborpine.example", "team_security")
    james = signed_in(api, "j.richardson@harborpine.example", "team_ops")

    done = connect(gw, systems, priya, sam)
    check("1 Priya connects SharePoint for the team", done["sharepoint"]["done"] == 200, done)

    made = fs.post(
        "/v1/watches",
        json={
            "name": f"Policies {int(time.time()) % 10000}",
            "plugin": SHAREPOINT,
            "source": "files",
            "connectionId": done["sharepoint"]["account"],
            "values": {"sites": [g.SITE_HR], "libraries": [g.LIB_POLICIES]},
            "names": {"sites": {g.SITE_HR: "Human Resources"}, "libraries": {g.LIB_POLICIES: "Policies Library"}},
        },
        headers=james,
    )
    wid = str((data(made) or {}).get("id") or "wat_missing")
    check("2 James watches the Policies Library", made.status_code == 201, made.text[:300])

    saved = flows.post("/v1/workflows/definitions", json={"definition": definition(wid)}, headers=TEAM)
    live = data(flows.post(f"/v1/workflows/definitions/{WID}/publish-requests", json={}, headers=TEAM)) or {}
    check(
        "3 a workflow whose first step is Files changed on that folder goes live",
        saved.status_code == 201 and live.get("status") == "approved",
        {"save": [saved.status_code, saved.text[:300]], "publish": live},
    )

    def checked() -> dict[str, Any]:
        asked = fs.post(f"/v1/watches/{wid}/check", headers=james)
        assert asked.status_code == 202, asked.text
        return until(lambda: (w := data(fs.get(f"/v1/watches/{wid}", headers=james)) or {}) and not w.get("checking") and w, 120) or {}

    first = checked()
    check("4 James presses Check now and the check brings the library in", bool(first.get("lastCheckAt")), first.get("lastCheck"))

    def batches(n: int) -> list[dict[str, Any]] | None:
        found = (data(flows.get(f"/v1/workflows/{WID}/batches", headers=TEAM)) or {}).get("data") or []
        return found if len(found) >= n else None

    def page(bid: str) -> dict[str, Any]:
        return data(flows.get(f"/v1/batches/{bid}", headers=TEAM)) or {}

    def started(bid: str, n: int) -> dict[str, Any] | None:
        p = page(bid)
        return p if sum(1 for r in p.get("rows") or [] if r.get("runId")) >= n else None

    [check_batch] = until(lambda: batches(1), 60) or [{}]
    one = until(lambda: started(str(check_batch.get("id")), 3), 60) or page(str(check_batch.get("id")))
    names = sorted(r["input"]["name"] for r in one.get("rows") or [] if r.get("runId"))
    too_large = [r for r in one.get("rows") or [] if r.get("failureCode") == "too_large"]
    check(
        "5 within seconds a batch of the check lists the files, a run starts for each new file, and the 30 MB file starts none",
        check_batch.get("origin") == "check"
        and len(names) == 3
        and len(too_large) == 1
        and OVERSIZE_NAME in str(too_large[0]["input"]["path"])
        and not too_large[0].get("runId"),
        {"batch": check_batch, "started": names, "rows": one.get("rows")},
    )

    add_midsize(systems)
    checked()
    newest = until(lambda: batches(2), 60) or []
    latest = until(lambda: started(str(newest[0].get("id")), 1), 60) if newest else None
    rows = (latest or {}).get("rows") or []
    check(
        "6 a file added to the folder starts one more run, in a new batch, and the files already read start none",
        len(newest) == 2 and len(rows) == 1 and MIDSIZE_NAME in str(rows[0]["input"]["path"]) and bool(rows[0]["runId"]),
        {"batches": [(b.get("id"), b.get("total")) for b in newest], "rows": rows},
    )

    stop = fs.delete(f"/v1/watches/{wid}", headers=james)
    check(
        "7 Stop watching is refused while the workflow starts from the folder, naming it",
        stop.status_code == 409 and "Read each policy" in stop.text,
        [stop.status_code, stop.text[:300]],
    )

finish()
