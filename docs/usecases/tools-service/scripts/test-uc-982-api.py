"""uc-982, api layer: docs/usecases/tools-service/tools-outcomes-on-staging.md, job 3. The Apps list tells people the
truth about each app: an app shown as needing sign-in has no tool that answers through it, and an app whose test
call is refused is not shown as connected. Runs on the staging app only: the roles team's admin reads the list and
runs each team account's test call, and the builder tries one read tool of each app shown as needing sign-in. A test
call writes the app's health and state, as the Test button does for a person; the script reads both back and
changes no app."""

from __future__ import annotations

from typing import Any

from on_staging import rows
from usecase_harness import check, client, data, finish, scratch



# A refusal the service gives a test for a stated reason: the account has no test address, or nobody is signed in. It is
# an answer to the test, not a failure of it; the shown state must not claim more than the refusal allows.
REFUSALS = {
    "test_path_missing": lambda state: state != "connected",
    "not_signed_in": lambda state: state == "needs_sign_in",
}


def refusal_code(res: Any) -> str | None:
    """The code of a 400 the service gives a test for a reason in REFUSALS, else None."""
    try:
        code = (res.json().get("error") or {}).get("code")
    except ValueError:
        return None
    return code if res.status_code == 400 and code in REFUSALS else None


def a_read_tool(directory: Any, app: dict[str, Any]) -> dict[str, Any] | None:
    """One published read tool of the app that takes a single field, so a try needs no record the app must hold. The
    directory names a tool's app by its module (`module:<id>`), the Apps list by the app's own id: both are matched."""
    modules = {f"module:{m}" for m in app.get("moduleIds") or []}
    for tool in rows(directory.get("/v1/tools", params={"pageSize": 200})):
        owner = (tool.get("app") or {}).get("id")
        required = (tool.get("inputSchema") or {}).get("required") or []
        if owner in modules | {app["id"]} and tool.get("access") == "read" and len(required) == 1:
            return tool
    return None


with (
    scratch() as run,
    client("tools", "admin", run) as tools,
    client("tools", "builder", run) as builder,
    client("agents", "builder", run) as directory,
):
    apps = rows(tools.get("/v1/apps", params={"pageSize": 100}))
    check("the team admin sees the team's apps (at least one)", bool(apps), len(apps))
    compared = 0
    for app in apps:
        name = app.get("name")
        state = app.get("appState")
        # An app's accounts have their own ids (a plugin's is `ca_...`), read from the app, never the app's id.
        accounts = rows(tools.get(f"/v1/apps/{app['id']}/accounts")) if app.get("accountsCount") else []
        for account in accounts:
            tested = tools.post(f"/v1/apps/{app['id']}/accounts/{account['id']}/test", json={})
            if (code := refusal_code(tested)) is not None:
                after = rows(tools.get("/v1/apps", params={"pageSize": 100}))
                state = next((a for a in after if a.get("id") == app["id"]), {}).get("appState")
                compared += 1
                check(
                    f"{name}: shown as '{state}' agrees with the test call's refusal ({code})",
                    REFUSALS[code](state),
                    tested.text[:200],
                )
                continue
            check(
                f"{name}: the test call answers (200)",
                tested.status_code == 200,
                f"{tested.status_code} {tested.text[:200]}",
            )
            if tested.status_code != 200:
                continue
            # The answer is the account's detail: its `status` is the stored state (draft, healthy, error, ...) and
            # what the test call said is `health.status` ("ok" or "failed").
            result = (data(tested) or {}).get("health") or {}
            # The state the list shows after the test, which is what the test call just wrote.
            after = rows(tools.get("/v1/apps", params={"pageSize": 100}))
            state = next((a for a in after if a.get("id") == app["id"]), {}).get("appState")
            compared += 1
            check(
                f"{name}: shown as '{state}' agrees with its test call ({result.get('status')})",
                (result.get("status") == "ok") == (state == "connected"),
                result.get("message") or result.get("status"),
            )
        if state != "needs_sign_in":
            continue
        tool = a_read_tool(directory, app)
        if tool is None:
            continue
        field = tool["inputSchema"]["required"][0]
        tried = data(builder.post("/v1/tool-modules/tries", json={"tool": tool["name"], "input": {field: "a"}})) or {}
        notes = [str(line.get("message")) for line in tried.get("log", [])]
        check(
            f"{name}: shown as needing sign-in, so its tool {tool['name']} does not sign in through an account",
            not any(n.startswith("Signed in through") for n in notes),
            notes[-2:],
        )
    check("at least one app's shown state was compared with its test call", compared > 0, f"{compared} of {len(apps)}")

finish()
