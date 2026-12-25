"""Deciding a workflow's first publish, by failure mode: with no version live yet the owning team is not found, so an
admin of another team approves, rejects or returns it, or is told that its agent is paused. Every case drives the real
routes on PostgreSQL and SQL Server."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.settings import Settings
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.api.test_agent_used_in import summary_on
from tests.conftest import SEED, FakeGraphModels, emptied, started
from tests.engine.test_lifecycle_rights import introspect, jwks, person

ADMIN_A = person("ann", "team_a", "admin")
ADMIN_B = person("bea", "team_b", "admin")
BUILDER_A = person("alf", "team_a", "builder")


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        yield request.getfixturevalue("database_url")
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


def _data(r: Any, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()["data"]


async def an_agent(c: AsyncClient, who: dict[str, str], *, published: bool = True) -> str:
    made = _data(
        await c.post("/v1/agents", json={"name": f"Checker {uuid4().hex[:6]}", "role": "Checks"}, headers=who), 201
    )
    if published:
        done = await c.post(f"/v1/agents/{made['id']}/publish-requests", json={"version": 1, "note": "go"}, headers=who)
        assert done.status_code == 201, done.text
    return str(made["id"])


async def save_naming(c: AsyncClient, agent_id: str) -> str:
    """Team A's builder saves a workflow whose step `summarise` runs `agent_id`."""
    wid = f"flow_{uuid4().hex[:8]}"
    d = summary_on(agent_id)
    d["id"], d["name"] = wid, "Customer summary"
    _data(await c.post("/v1/workflows/definitions", json={"definition": d}, headers=BUILDER_A), 201)
    return wid


async def publish_naming(c: AsyncClient, agent_id: str) -> tuple[Any, str]:
    """Team A's builder saves a workflow whose step `summarise` runs `agent_id` and asks to publish it."""
    wid = await save_naming(c, agent_id)
    return await c.post(f"/v1/workflows/definitions/{wid}/publish-requests", json={}, headers=BUILDER_A), wid


async def set_paused(c: AsyncClient, agent_id: str, paused: bool) -> None:
    _data(await c.post(f"/v1/agents/{agent_id}/paused", json={"paused": paused}, headers=ADMIN_A))


@pytest.fixture
async def reviewed(url: str) -> AsyncIterator[tuple[AsyncClient, Any]]:
    """The stack and its runtime: agents publish at once, then `reviews_on` makes a workflow publish wait in Reviews."""
    engine: AsyncEngine = create_async_engine(url)
    settings = Settings(database_url=url, seed_dir=SEED)
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents")),
    )
    try:
        if url.startswith("postgresql"):
            await emptied(engine)
        async with started(engine, settings, FakeGraphModels(), auth=auth) as (app, client):
            yield client, app.state.runtime
    finally:
        await engine.dispose()


async def review_waiting(c: AsyncClient, rt: Any, agent_id: str) -> tuple[str, str]:
    """A publish of a workflow running `agent_id`, waiting in Reviews: (workflow id, request id)."""
    rt.settings = rt.settings.model_copy(update={"registry_auto_approve": False})
    r, wid = await publish_naming(c, agent_id)
    review = _data(r, 201)
    assert review["status"] == "pending", review
    return wid, str(review["id"])


async def decide(c: AsyncClient, request_id: str, decision: str, who: dict[str, str] = ADMIN_A) -> Any:
    body: dict[str, Any] = {"decision": decision}
    if decision != "approved":
        body["reason"] = "Not this week"
    return await c.post(f"/v1/publish-requests/{request_id}/decision", json=body, headers=who)


def not_their_review(r: Any) -> None:
    """The refusal a decision gets from an admin of a team that does not own what the request ships."""
    assert r.status_code == 403 and r.json()["error"]["code"] == "role_required", r.text


async def still_waiting(c: AsyncClient, wid: str, request_id: str) -> None:
    assert _data(await c.get(f"/v1/publish-requests/{request_id}", headers=ADMIN_A))["status"] == "pending"
    assert _data(await c.get(f"/v1/workflows/definitions/{wid}", headers=BUILDER_A))["liveVersion"] is None


async def test_another_teams_admin_cannot_approve_a_workflows_first_publish(
    reviewed: tuple[AsyncClient, Any],
) -> None:
    # Before a first version is live the workflow serves nothing, and its owning team must still be found.
    c, rt = reviewed
    wid, request_id = await review_waiting(c, rt, await an_agent(c, ADMIN_A))
    not_their_review(await decide(c, request_id, "approved", ADMIN_B))
    await still_waiting(c, wid, request_id)


async def test_another_teams_admin_approving_a_first_publish_is_not_told_its_agent_is_paused(
    reviewed: tuple[AsyncClient, Any],
) -> None:
    c, rt = reviewed
    agent_id = await an_agent(c, ADMIN_A)
    name = _data(await c.get(f"/v1/agents/{agent_id}", headers=ADMIN_A))["name"]
    wid, request_id = await review_waiting(c, rt, agent_id)
    await set_paused(c, agent_id, True)
    r = await decide(c, request_id, "approved", ADMIN_B)
    assert name not in r.text and "paused" not in r.text.lower(), r.text
    not_their_review(r)
    await still_waiting(c, wid, request_id)


@pytest.mark.parametrize("decision", ["rejected", "returned"])
async def test_another_teams_admin_cannot_turn_down_a_workflows_first_publish(
    reviewed: tuple[AsyncClient, Any], decision: str
) -> None:
    c, rt = reviewed
    wid, request_id = await review_waiting(c, rt, await an_agent(c, ADMIN_A))
    not_their_review(await decide(c, request_id, decision, ADMIN_B))
    await still_waiting(c, wid, request_id)
