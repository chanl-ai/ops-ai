"""DELETE /v1/agents/{id} counts the uses of every team, by failure mode: an unretired chat embed or a workflow of
another team answers from the agent and the delete goes through, so that team's page or workflow breaks; the refusal
names the other team's embed or workflow, or names a team the caller cannot view; a use in another account blocks the
delete; or, with no use anywhere, the delete is refused.

An agent belongs to one team, and the routes of another team answer 404 for it, so team B's use of team A's agent is
stored as the store holds it (an embed row, a workflow definition) rather than made through team B's routes. Every
case runs on PostgreSQL and SQL Server."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope, tenant_tx
from ops_agents.store.widget_deployments import widget_deployments
from ops_engine.store import DefinitionStore
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.api.test_agent_used_in import summary_on
from tests.api.test_team_isolation import _two_teams
from tests.conftest import SEED, FakeGraphModels, emptied, started
from tests.engine.test_lifecycle_rights import TENANT, introspect, jwks, person

AT = "2026-12-23T09:00:00.000Z"
ELSEWHERE = "acct_elsewhere"
TEAM_NAMES = {"team_a": "Alpha Desk", "team_b": "Bravo Desk"}
EMBED, FLOW = "Bravo help site", "Bravo refunds flow"

# The agent's own team, and two callers acting in it: one who may also view team B, one who may not.
ADMIN_A = person("ann", "team_a", "admin")
VIEWS_B = _two_teams("vic", "team_a", {"team_a": "admin", "team_b": "viewer"})


class _Names:
    async def name(self, team_id: str) -> str | None:
        return TEAM_NAMES.get(team_id)


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


@pytest.fixture
async def stack(url: str) -> AsyncIterator[tuple[AsyncClient, AsyncEngine]]:
    engine = create_async_engine(url)
    settings = Settings(database_url=url, seed_dir=SEED)
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents")),
    )
    try:
        if url.startswith("postgresql"):
            await emptied(engine)
        async with started(engine, settings, FakeGraphModels(), auth=auth) as (app, client):
            app.state.runtime.team_names = _Names()
            yield client, engine
    finally:
        await engine.dispose()


def _data(r: Any, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()["data"]


async def team_a_agent(c: AsyncClient) -> str:
    """A published agent of team A."""
    made = _data(
        await c.post("/v1/agents", json={"name": f"Payee {uuid4().hex[:6]}", "role": "Checks"}, headers=ADMIN_A), 201
    )
    agent_id = str(made["id"])
    published = await c.post(
        f"/v1/agents/{agent_id}/publish-requests", json={"version": 1, "note": "go"}, headers=ADMIN_A
    )
    assert published.status_code == 201, published.text
    return agent_id


async def embed_of(engine: AsyncEngine, agent_id: str, *, team: str = "team_b", tenant: str = TENANT) -> None:
    """An unretired chat embed of `team` in `tenant` that answers from the agent."""
    with isolation.scope(tenant, team):
        async with tenant_tx(engine) as conn:
            await conn.execute(
                widget_deployments.insert().values(
                    id=f"wd_{uuid4().hex[:10]}",
                    team_id=team,
                    name=EMBED,
                    agent_id=agent_id,
                    origins=["https://help.example"],
                    paused=False,
                    created_by="bea@harborpine.example",
                    created_at=AT,
                    updated_at=AT,
                )
            )


async def workflow_of(engine: AsyncEngine, agent_id: str, *, team: str = "team_b", tenant: str = TENANT) -> None:
    """A workflow of `team` in `tenant` with an agent step on the agent, saved as a draft."""
    wid = f"flow_{uuid4().hex[:8]}"
    d = summary_on(agent_id)
    d["id"], d["name"] = wid, FLOW
    with tenant_scope(tenant):
        await DefinitionStore(EngineTransactions(engine)).publish(
            wid, name=FLOW, definition=d, digest=wid.ljust(64, "w"), now=AT, by="bea@harborpine.example", team=team
        )


async def still_answers(c: AsyncClient, agent_id: str) -> None:
    assert (await c.get(f"/v1/agents/{agent_id}", headers=ADMIN_A)).status_code == 200


async def test_an_embed_of_another_team_blocks_the_delete(stack: tuple[AsyncClient, AsyncEngine]) -> None:
    c, engine = stack
    agent_id = await team_a_agent(c)
    await embed_of(engine, agent_id)
    refused = await c.delete(f"/v1/agents/{agent_id}", headers=ADMIN_A)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "in_use", refused.text
    await still_answers(c, agent_id)


async def test_a_workflow_of_another_team_blocks_the_delete(stack: tuple[AsyncClient, AsyncEngine]) -> None:
    c, engine = stack
    agent_id = await team_a_agent(c)
    await workflow_of(engine, agent_id)
    refused = await c.delete(f"/v1/agents/{agent_id}", headers=ADMIN_A)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "in_use", refused.text
    assert "used by 1 workflow in 1 other team" in refused.text
    await still_answers(c, agent_id)


async def test_the_refusal_counts_the_uses_and_names_the_other_team_only_to_a_caller_who_views_it(
    stack: tuple[AsyncClient, AsyncEngine],
) -> None:
    c, engine = stack
    agent_id = await team_a_agent(c)
    await embed_of(engine, agent_id)
    await workflow_of(engine, agent_id)
    for who, headers, names_team in (
        ("a caller of team A only", ADMIN_A, False),
        ("a viewer of team B", VIEWS_B, True),
    ):
        refused = await c.delete(f"/v1/agents/{agent_id}", headers=headers)
        assert refused.status_code == 409, f"{who}: {refused.text}"
        text = refused.text
        assert "used by 1 chat embed" in text and "1 workflow" in text and "1 other team" in text, f"{who}: {text}"
        assert EMBED not in text and FLOW not in text, f"{who}: team B's own names are shown: {text}"
        assert ("Bravo Desk" in text) is names_team and "team_b" not in text.replace("Bravo Desk", ""), f"{who}: {text}"


async def test_a_use_in_another_account_does_not_block_the_delete(stack: tuple[AsyncClient, AsyncEngine]) -> None:
    c, engine = stack
    agent_id = await team_a_agent(c)
    await embed_of(engine, agent_id, tenant=ELSEWHERE)
    await workflow_of(engine, agent_id, tenant=ELSEWHERE)
    deleted = await c.delete(f"/v1/agents/{agent_id}", headers=ADMIN_A)
    assert deleted.status_code == 204, deleted.text
    assert (await c.get(f"/v1/agents/{agent_id}", headers=ADMIN_A)).status_code == 404


async def test_an_agent_no_team_uses_is_deleted(stack: tuple[AsyncClient, AsyncEngine]) -> None:
    c, _ = stack
    agent_id = await team_a_agent(c)
    assert (await c.delete(f"/v1/agents/{agent_id}", headers=ADMIN_A)).status_code == 204
    assert (await c.get(f"/v1/agents/{agent_id}", headers=ADMIN_A)).status_code == 404
