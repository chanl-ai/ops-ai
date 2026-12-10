"""uc-995, api layer: docs/usecases/tools-service/a-team-is-never-offered-another.md.
A tool one team published is offered to that team's agents and to nobody else's, and a request that names no team is
not offered any team's tool (services/tools-service/src/ops_tools/app.py, `team_view`; registry.py, `grantable`)."""

from __future__ import annotations

import time

from fake_bank_https import HOST, fake_bank
from main_chains import SECURITY, publish_bank_module
from usecase_harness import TOOLS_PORT, agents, check, data, finish, in_team, local_url, service_headers, tools

RUN = int(time.time())
LENDING, CARDS = "team_lending", "team_cards"


def asking(team: str | None) -> dict[str, str]:
    """The token agents-service sends: the tenant it acts for, and the team of the request when it has one."""
    return service_headers("tools", scopes=["tools:view"], team=team)


def offered(gw, team: str | None) -> set[str]:  # type: ignore[no-untyped-def]
    return {str(o["name"]) for o in data(gw.get("/v1/grantable-operations", headers=asking(team)))}


# A module's security review opens and is decided in agents-service's Reviews, so publishing one needs agents-service
# up beside tools-service, and Security's sign-in (SECURITY) to decide it; the team's own headers read the module back.
with fake_bank() as bank, agents(gateway_url=local_url(TOOLS_PORT)), tools(settings=bank.settings) as gw:
    gw.post("/v1/egress/hosts", json={"value": HOST, "note": "uc-995 mock upstream"})
    gw.post("/v1/egress/ranges", json={"value": bank.range, "note": "uc-995 mock upstream network"})
    _, tool, _ = publish_bank_module(gw, RUN, approval=False, team=in_team(LENDING), security=SECURITY)
    check("1 the Lending Ops builder published a read tool", bool(tool), tool)

    check("2 Lending Ops is offered its own tool", tool in offered(gw, LENDING))
    check("3 Card Services is not offered Lending Ops' tool", tool not in offered(gw, CARDS))

    own = gw.get(f"/v1/tools/{tool}", headers=asking(LENDING))
    check("4 Lending Ops reads the tool's access", own.status_code == 200, own.status_code)
    other = gw.get(f"/v1/tools/{tool}", headers=asking(CARDS))
    check("5 Card Services is told the tool is not registered", other.status_code == 404, other.status_code)

    check("6 a request naming no team is not offered a team's tool", tool not in offered(gw, None))
    none = gw.get(f"/v1/tools/{tool}", headers=asking(None))
    check("7 a request naming no team is told the tool is not registered", none.status_code == 404, none.status_code)
finish()
