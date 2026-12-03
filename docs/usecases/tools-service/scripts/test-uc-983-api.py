"""uc-983, api layer: docs/usecases/tools-service/tools-outcomes-on-staging.md, job 4. A team admin adds an app on an
address the workspace has not allowed yet: the answer says it waits for Security, and Security has that request
waiting in Human Tasks, so nobody has to ask in another channel. Runs on the staging app only, as the roles team's
admin; the request is one per host and reused on each run, and the app is removed if it was made."""

from __future__ import annotations

from usecase_harness import check, client, data, finish, scratch

HOST = "mcp.tools-outcomes.example"  # a reserved name: no allow-list holds it and a request for it harms nothing
APP = {"name": "Docs search", "authKind": "none", "serverUrl": f"https://{HOST}/mcp"}

with scratch() as run, client("tools", "admin", run) as tools, client("agents", "admin", run) as agents:
    added = tools.post("/v1/apps", json=APP)
    held = data(added) if added.status_code == 202 else {}
    made = data(added).get("id") if added.status_code in (200, 201) else None
    check(
        "the add waits for Security on the address instead of failing",
        held.get("heldFor") == "security" and held.get("host") == HOST and bool(held.get("runKey")),
        f"{added.status_code} {added.text[:200]}",
    )
    again = tools.post("/v1/apps", json=APP)
    check(
        "a second add waits on the same request",
        again.status_code == 202 and data(again).get("runKey") == held.get("runKey"),
        f"{again.status_code} {again.text[:200]}",
    )
    task = agents.get(f"/reviews/{held.get('runKey')}") if held.get("runKey") else None
    seen = data(task) if task is not None and task.status_code == 200 else {}
    check(
        "Security's request for the address is pending in Human Tasks",
        seen.get("status") == "pending" and (seen.get("egressHost") or {}).get("host") == HOST,
        f"{task.status_code if task is not None else 'no task'} {str(seen)[:200]}",
    )
    if made:
        tools.delete(f"/v1/apps/{made}")

finish()
