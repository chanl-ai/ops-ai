"""uc-983, api layer: docs/usecases/tools-service/tools-outcomes-on-staging.md, job 4. A team admin adds an app on an
address the workspace has not allowed yet: the answer says it waits for Security, and Security has that request
waiting in Human Tasks, so nobody has to ask in another channel. Runs on the staging app only, as the roles team's
admin and security accounts. The address is the run's own, so no request or allow-list entry outlives it: the
request is rejected as Security and the app is removed in a finally."""

from __future__ import annotations

from usecase_harness import check, client, data, finish, scratch

with scratch() as run, client("tools", "admin", run) as tools, client("agents", "security", run) as security:
    # A reserved name carrying the run's prefix: no allow-list holds it, a request for it harms nothing and a sweep
    # finds what a killed run left.
    host = f"{run.prefix}.tools-outcomes.example"
    app = {"name": run.name("docs-search"), "authKind": "none", "serverUrl": f"https://{host}/mcp"}
    held, made, key = {}, None, None
    try:
        added = tools.post("/v1/apps", json=app)
        held = data(added) if added.status_code == 202 else {}
        made = data(added).get("id") if added.status_code in (200, 201) else None
        key = held.get("runKey")
        check(
            "the add waits for Security on the address instead of failing",
            held.get("heldFor") == "security" and held.get("host") == host and bool(key),
            f"{added.status_code} {added.text[:200]}",
        )
        again = tools.post("/v1/apps", json=app)
        check(
            "a second add waits on the same request",
            again.status_code == 202 and data(again).get("runKey") == key,
            f"{again.status_code} {again.text[:200]}",
        )
        task = security.get(f"/reviews/{key}") if key else None
        seen = data(task) if task is not None and task.status_code == 200 else {}
        check(
            "Security's request for the address is pending in Human Tasks",
            seen.get("status") == "pending" and (seen.get("egressHost") or {}).get("host") == host,
            f"{task.status_code if task is not None else 'no task'} {str(seen)[:200]}",
        )
    finally:
        if key:
            decided = security.post(f"/reviews/{key}/decision", json={"decision": "rejected"})
            check("the run's request is rejected on the way out (200)", decided.status_code == 200, decided.text[:200])
        if made:
            tools.delete(f"/v1/apps/{made}")

finish()
