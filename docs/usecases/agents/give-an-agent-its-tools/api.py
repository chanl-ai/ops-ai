# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-086, api layer: docs/usecases/agents/give-an-agent-its-tools/page.md, checks 13 to 15. A builder gives an agent its
tools one app at a time on the target's tools. A new agent holds no tool. The builder finds an app by the name of one of
its tools, lists that app's tools, grants all of them in one save and reads the app back with every tool counted and
marked as granted. An app nobody has answers 404, and a granted agent that is then paused is still named by the lists a
person removes it from. The tools-service outage case is a service test (the page's Details). No model is called."""

from __future__ import annotations

from collections import Counter
from typing import Any

import httpx
from usecase_harness import check, client, data, finish, save_agent, scratch


def listed_grants(api: httpx.Client, agent_id: str) -> tuple[list[str], list[str]]:
    """The tools the agent holds, and the ones its page can draw: each app's granted tools, then the grants the agent's
    own read says are no longer offered."""
    seen: dict[str, Any] = data(api.get(f"/v1/agents/{agent_id}")) or {}
    path = f"/v1/agents/{agent_id}/tool-apps"
    apps = (data(api.get(path, params={"granted": "true", "limit": 100})) or {}).get("data") or []
    drawn = [str(t) for t in seen.get("staleToolIds") or []]
    for a in apps:
        tools = api.get(f"{path}/{a['id']}/tools", params={"granted": "true", "limit": 100})
        drawn += [str(t["id"]) for t in (data(tools) or {}).get("data") or []]
    return sorted(str(t) for t in seen.get("toolIds") or []), sorted(drawn)


with scratch() as run, client("agents", "builder", run) as api:
    made = api.post("/v1/agents", json={"name": run.name("tools-by-app"), "role": "Reads"})
    assert made.status_code == 201, made.text[:300]
    agent = data(made)["id"]
    apps_path = f"/v1/agents/{agent}/tool-apps"

    # The app to choose: the system that holds the most of the tools this stack offers.
    listed = data(api.get("/v1/tools", params={"pageSize": 200}))["data"]
    own = [t for t in listed if not str(t["id"]).startswith(("workflow:", "agent:"))]
    system = Counter(str(t["server"]) for t in own).most_common(1)[0][0]
    wanted = sorted(str(t["id"]) for t in own if t["server"] == system)
    assert len(wanted) > 1, f"the fixture offers one tool under {system}"

    found = api.get(apps_path, params={"search": wanted[0]})
    hits: list[dict[str, Any]] = (data(found) or {}).get("data") or []
    app: dict[str, Any] = next((a for a in hits if a.get("name") == system), {})
    tools_path = f"{apps_path}/{app.get('id')}/tools"
    offered = api.get(tools_path, params={"limit": 100})
    rows: list[dict[str, Any]] = (data(offered) or {}).get("data") or []
    check(
        "13 searching a tool's name finds its app with the tool under it, and the app lists its own tools, none granted",
        found.status_code == 200
        and [m["id"] for m in app.get("matches") or []] == [wanted[0]]
        and app.get("toolsGranted") == 0
        and app.get("toolsOffered") == len(wanted)
        and offered.status_code == 200
        and sorted(r["id"] for r in rows) == wanted
        and not any(r["granted"] for r in rows),
        {"http": found.status_code, "app": app, "tools": [(r.get("id"), r.get("granted")) for r in rows], "wanted": wanted},
    )

    saved = save_agent(api, agent, {"toolIds": wanted})
    held = (data(api.get(apps_path, params={"granted": "true", "limit": 100})) or {}).get("data") or []
    after = (data(api.get(tools_path, params={"limit": 100})) or {}).get("data") or []
    check(
        "14 every tool of the app is granted in one save, and the agent's apps are that one app with every tool counted and marked",
        saved.status_code == 200
        and sorted((data(saved) or {}).get("toolIds") or []) == wanted
        and [(a["name"], a["toolsGranted"], a["toolsOffered"]) for a in held] == [(system, len(wanted), len(wanted))]
        and sorted(r["id"] for r in after if r["granted"]) == wanted,
        {"apps": [(a.get("name"), a.get("toolsGranted")) for a in held], "granted": [r.get("granted") for r in after]},
    )

    unknown = api.get(f"{apps_path}/app_nobody_has/tools")

    # A second agent, live, granted to the first as a tool and then paused: it is no longer offered.
    helper = data(api.post("/v1/agents", json={"name": run.name("helper"), "role": "Helps"}))
    live = api.post(
        f"/v1/agents/{helper['id']}/publish-requests", json={"version": helper["version"], "note": "x"}
    )
    assert live.status_code == 201, live.text[:300]
    grant = f"agent:{helper['id']}"
    both = save_agent(api, agent, {"toolIds": [*wanted, grant]})
    assert both.status_code == 200, both.text[:300]
    paused = api.post(f"/v1/agents/{helper['id']}/paused", json={"paused": True})
    assert paused.status_code == 200, paused.text[:300]
    options = data(api.get("/v1/tools/options", params={"ids": [grant]})) or {}
    held, drawn = listed_grants(api, agent)
    check(
        "15 an app nobody has answers 404, and a granted agent that was paused is no longer offered but is still listed among the tools the agent holds",
        unknown.status_code == 404
        and (unknown.json().get("error") or {}).get("code") == "not_found"
        and not options.get("data")
        and grant in held
        and drawn == held,
        {"unknown": unknown.status_code, "offered": options.get("data"), "held": held, "listed": drawn},
    )

finish()
