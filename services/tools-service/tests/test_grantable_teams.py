"""Which team's tools GET /v1/grantable-operations and GET /v1/tools/{name} show, by failure mode, through the routes
with the service token agents-service sends (the tenant, and a team only when the request has one):

- a request naming no team is offered, or can read the access of, a tool a team owns;
- a request naming one team is offered another team's tool.

A team's own tools, workspace-level tools (no team) and a tool another team's workflow was granted stay visible."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_tools.store.modules import ModuleStore

from .conftest import Api

# The seed's Equifax module belongs to Lending Ops and is granted to no other team.
LENDING, CARDS = "team_lending", "team_cards"
LENDING_TOOL = "run_credit_check"
WORKSPACE_MODULE = "mod_runtime_demo"  # the seed's module with no team


def asking(tenant: str, team: str | None) -> dict[str, str]:
    token = mint_service_token(
        dev_service_signer(),
        service="agents",
        audience="tools",
        tenant_id=tenant,
        scopes=["tools:view"],
        team_id=team,
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


async def offered(api: Api, team: str | None) -> list[dict[str, str]]:
    r = await api.client.get("/v1/grantable-operations", headers=asking(api.tenant, team))
    assert r.status_code == 200, r.text
    return list(r.json()["data"])


async def test_a_request_naming_no_team_is_offered_no_tool_a_team_owns(api: Api, engine: AsyncEngine) -> None:
    # Fails while team_view returns no filter for a token without a team and grantable then reads every team's modules.
    rows = await offered(api, None)
    owned = {m["id"] for m in await ModuleStore(engine).all_teams(api.tenant) if m["team_id"]}
    assert not {r["moduleId"] for r in rows} & owned, sorted({r["moduleId"] for r in rows} & owned)
    assert WORKSPACE_MODULE in {r["moduleId"] for r in rows}, "a workspace-level module stays offered to everyone"


async def test_a_team_is_offered_its_own_tool_and_never_another_teams(api: Api) -> None:
    # Holds today; it fails if the fix closes the list for everyone, or opens another team's modules to a team.
    assert LENDING_TOOL in {r["name"] for r in await offered(api, LENDING)}
    assert LENDING_TOOL not in {r["name"] for r in await offered(api, CARDS)}


async def test_another_teams_tool_reads_as_not_registered_to_a_team_or_to_no_team(api: Api) -> None:
    # Fails while a name lookup with no team resolves against every team's modules and reports their access policy.
    unknown = await api.client.get("/v1/tools/no_such_tool_anywhere", headers=asking(api.tenant, None))
    assert unknown.status_code == 404
    own = await api.client.get(f"/v1/tools/{LENDING_TOOL}", headers=asking(api.tenant, LENDING))
    assert own.status_code == 200, own.text
    for team in (CARDS, None):
        r = await api.client.get(f"/v1/tools/{LENDING_TOOL}", headers=asking(api.tenant, team))
        assert r.status_code == 404, (team, r.status_code, r.text)
        assert r.json()["error"]["code"] == unknown.json()["error"]["code"]
