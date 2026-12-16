"""uc-995, api layer: docs/usecases/tools-service/a-team-is-never-offered-another.md.
A tool one team published is offered to that team's agents and to nobody else's, and a request that names no team is
not offered any team's tool and cannot call or decide one, yet still reaches the workspace's own
(services/tools-service/src/ops_tools/app.py, `team_view`; registry.py, `grantable`)."""

from __future__ import annotations

import time

from fake_bank_https import HOST, fake_bank
from main_chains import SECURITY, publish_bank_module
from usecase_harness import TOOLS_PORT, agents, check, data, finish, in_team, local_url, service_headers, tools

RUN = int(time.time())
LENDING, CARDS = "team_lending", "team_cards"
WORKSPACE_MODULE = "mod_platform_tools"  # the module with no team that every tenant has: every team and request reads it


def asking(team: str | None) -> dict[str, str]:
    """The token agents-service sends: the tenant it acts for, and the team of the request when it has one."""
    return service_headers("tools", scopes=["tools:view"], team=team)


def rows(gw, team: str | None) -> list[dict[str, object]]:  # type: ignore[no-untyped-def]
    return list(data(gw.get("/v1/grantable-operations", headers=asking(team))))


def offered(gw, team: str | None) -> set[str]:  # type: ignore[no-untyped-def]
    return {str(o["name"]) for o in rows(gw, team)}


# A module's security review opens and is decided in agents-service's Reviews, so publishing one needs agents-service
# up beside tools-service, and Security's sign-in (SECURITY) to decide it; the team's own headers read the module back.
with fake_bank() as bank, agents(gateway_url=local_url(TOOLS_PORT)), tools(settings=bank.settings) as gw:
    gw.post("/v1/egress/hosts", json={"value": HOST, "note": "uc-995 mock upstream"})
    gw.post("/v1/egress/ranges", json={"value": bank.range, "note": "uc-995 mock upstream network"})
    module, tool, _ = publish_bank_module(gw, RUN, approval=False, team=in_team(LENDING), security=SECURITY)
    shown = data(gw.get(f"/v1/tool-modules/{module}", headers=in_team(LENDING)))
    mine = {str(o["name"]) for o in shown["operations"]}
    published = shown["status"] == "published" and tool in mine
    check("1 the Lending Ops module is published with its read tool", published, shown["status"])

    check("2 Lending Ops is offered its own tool", tool in offered(gw, LENDING))
    check("3 Card Services is not offered Lending Ops' tool", tool not in offered(gw, CARDS))

    own = gw.get(f"/v1/tools/{tool}", headers=asking(LENDING))
    check("4 Lending Ops reads the tool's access", own.status_code == 200, own.status_code)
    other = gw.get(f"/v1/tools/{tool}", headers=asking(CARDS))
    check("5 Card Services is told the tool is not registered", other.status_code == 404, other.status_code)

    check("6 a request naming no team is not offered a team's tool", tool not in offered(gw, None))
    none = gw.get(f"/v1/tools/{tool}", headers=asking(None))
    check("7 a request naming no team is told the tool is not registered", none.status_code == 404, none.status_code)

    # Closing the list for a request with no team must not also hide the workspace's own tools, which it still runs.
    workspace = sorted({str(r["name"]) for r in rows(gw, None) if r["moduleId"] == WORKSPACE_MODULE})
    check("8 a request naming no team is still offered the workspace's own tools", bool(workspace), workspace[:3])
    shared = gw.get(f"/v1/tools/{workspace[0] if workspace else 'no_workspace_tool'}", headers=asking(None))
    check("9 a request naming no team reads a workspace tool's access", shared.status_code == 200, shared.status_code)

    # The same request cannot run, or ask the gateway to decide, a tool a team owns; the refusal comes before the
    # tool's own input check, so an empty input is enough to tell the two apart.
    call = {"tool": tool, "input": {}, "key": f"uc-995-{RUN}", "runContext": {"act": "uc-995"}}
    called = gw.post("/v1/calls", json=call, headers=asking(None))
    refusal = called.json().get("error", {}).get("code")
    check(
        "10 a request naming no team cannot call the team's tool",
        (called.status_code, refusal) == (403, "team_forbidden"),
        called.text[:200],
    )
    deciding = service_headers("tools", scopes=["tools:view", "tools:approve"], team=None)
    decided = gw.post("/v1/calls/decide", json=call, headers=deciding).json().get("data", {})
    check(
        "11 a request naming no team is told the call is refused",
        (decided.get("verdict"), decided.get("code")) == ("refuse", "team_forbidden"),
        decided,
    )

    # Closing the team's tool to a request with no team must not close the workspace's own to it.
    named = workspace[0] if workspace else "no_workspace_tool"
    own = gw.post("/v1/calls", json={**call, "tool": named}, headers=asking(None))
    check(
        "12 a request naming no team still reaches a workspace tool",
        own.json().get("error", {}).get("code") != "team_forbidden",
        own.text[:200],
    )
finish()
