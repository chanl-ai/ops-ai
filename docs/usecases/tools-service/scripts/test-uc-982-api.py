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

SEARCH_FIELDS = {"query", "q", "search", "text"}


def a_read_tool(directory: Any, app_id: str) -> dict[str, Any] | None:
    """One published read tool of the app that searches by text, so a try answers without a real record id."""
    for tool in rows(directory.get("/v1/tools", params={"pageSize": 200})):
        schema = tool.get("inputSchema") or {}
        required = schema.get("required") or []
        if (tool.get("app") or {}).get("id") == app_id and tool.get("access") == "read" and len(required) == 1:
            if required[0] in SEARCH_FIELDS:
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
        tested = tools.post(f"/v1/apps/{app['id']}/accounts/{app['id']}/test", json={})
        if tested.status_code == 200:
            # The answer is the account's detail: its `status` is the stored state (draft, healthy, error, ...) and
            # what the test call said is `health.status` ("ok" or "failed").
            result = (data(tested) or {}).get("health") or {}
            # The state the list shows after the test, which is what the test call just wrote.
            after = rows(tools.get("/v1/apps", params={"pageSize": 100}))
            shown = next((a for a in after if a.get("id") == app["id"]), {})
            state = shown.get("appState")
            compared += 1
            check(
                f"{name}: shown as '{state}' agrees with its test call ({result.get('status')})",
                (result.get("status") == "ok") == (state == "connected"),
                result.get("message") or result.get("status"),
            )
        else:
            state = app.get("appState")
        if state != "needs_sign_in":
            continue
        tool = a_read_tool(directory, app["id"])
        if tool is None:
            continue
        field = tool["inputSchema"]["required"][0]
        tried = data(builder.post("/v1/tool-modules/tries", json={"tool": tool["name"], "input": {field: "a"}})) or {}
        check(
            f"{name}: shown as needing sign-in, so its tool {tool['name']} does not answer through it",
            not tried.get("ok"),
            [line.get("message") for line in tried.get("log", [])][-2:],
        )
    check("at least one app's shown state was compared with its test call", compared > 0, f"{compared} of {len(apps)}")

finish()
