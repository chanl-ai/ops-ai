"""Publishing a workflow checks its agent steps, by failure mode: a step naming another team's agent, an agent that does
not exist or one never published goes live and fails at its first run; the refusal differs between another team's
agent and an unknown one, which tells the publisher what other teams hold; or a live, published agent of the team is
refused. Every case drives the real publish route on PostgreSQL and SQL Server."""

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

STEP = "summarise"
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


@pytest.fixture
async def stack(url: str) -> AsyncIterator[AsyncClient]:
    engine: AsyncEngine = create_async_engine(url)
    settings = Settings(database_url=url, seed_dir=SEED)
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents")),
    )
    try:
        if url.startswith("postgresql"):
            await emptied(engine)
        async with started(engine, settings, FakeGraphModels(), auth=auth) as (_, client):
            yield client
    finally:
        await engine.dispose()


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


async def preview_of(c: AsyncClient, wid: str) -> dict[str, Any]:
    return dict(_data(await c.get(f"/v1/workflows/definitions/{wid}/publish-preview", headers=BUILDER_A)))


async def paused_agent(c: AsyncClient, who: dict[str, str]) -> str:
    agent_id = await an_agent(c, who)
    _data(await c.post(f"/v1/agents/{agent_id}/paused", json={"paused": True}, headers=who))
    return agent_id


def refusal(r: Any) -> dict[str, Any]:
    assert r.status_code == 422, r.text
    error: dict[str, Any] = r.json()["error"]
    assert error["code"] == "agent_not_available", r.text
    assert error["details"]["node"] == STEP and error["details"]["field"] == "agent", r.text
    assert STEP in error["message"], r.text
    return error


async def test_a_step_naming_another_teams_agent_is_refused_exactly_like_an_unknown_agent(stack: AsyncClient) -> None:
    c = stack
    theirs = await an_agent(c, ADMIN_B)
    unknown = f"ag_{uuid4().hex[:8]}"
    other = refusal((await publish_naming(c, theirs))[0])
    missing = refusal((await publish_naming(c, unknown))[0])
    # The refusal must not tell the publisher which ids other teams hold.
    assert other["message"].replace(theirs, "<id>") == missing["message"].replace(unknown, "<id>"), (other, missing)
    assert other["details"] == missing["details"], (other, missing)


async def test_a_step_naming_an_agent_nobody_made_is_refused(stack: AsyncClient) -> None:
    refusal((await publish_naming(stack, f"ag_{uuid4().hex[:8]}"))[0])


async def test_a_step_naming_an_agent_never_published_is_refused(stack: AsyncClient) -> None:
    draft = await an_agent(stack, ADMIN_A, published=False)
    refusal((await publish_naming(stack, draft))[0])


async def test_a_step_naming_a_live_published_agent_of_the_team_publishes_with_no_warning(stack: AsyncClient) -> None:
    c = stack
    mine = await an_agent(c, ADMIN_A)
    r, wid = await publish_naming(c, mine)
    assert r.status_code == 201, r.text
    preview = await preview_of(c, wid)
    assert [b for b in preview["blockers"] if b["node"] == STEP] == [], preview
    # A live agent is not a reason to warn: the warnings list exists and is empty.
    assert preview["warnings"] == [], preview


async def test_the_preview_warns_naming_the_step_when_its_agent_of_the_team_is_paused(stack: AsyncClient) -> None:
    c = stack
    wid = await save_naming(c, await paused_agent(c, ADMIN_A))
    preview = await preview_of(c, wid)
    assert [b for b in preview["blockers"] if b["node"] == STEP] == [], preview
    assert len(preview["warnings"]) == 1, preview
    warning = preview["warnings"][0]
    assert (warning["level"], warning["code"], warning["node"], warning["field"]) == (
        "warning",
        "agent_paused",
        STEP,
        "agent",
    ), warning
    assert "Summarise the customer" in warning["message"] and "paused" in warning["message"], warning


async def test_a_paused_agent_does_not_stop_the_publish(stack: AsyncClient) -> None:
    r, _ = await publish_naming(stack, await paused_agent(stack, ADMIN_A))
    assert r.status_code == 201, r.text


async def test_another_teams_paused_agent_stays_the_same_refusal_as_an_unknown_one_and_gives_no_warning(
    stack: AsyncClient,
) -> None:
    c = stack
    theirs = await paused_agent(c, ADMIN_B)
    theirs_name = _data(await c.get(f"/v1/agents/{theirs}", headers=ADMIN_B))["name"]
    other = await preview_of(c, await save_naming(c, theirs))
    missing = await preview_of(c, await save_naming(c, f"ag_{uuid4().hex[:8]}"))
    # Still a blocker, and the step is not also warned about: a warning would tell the publisher that another team's
    # agent exists and is paused.
    assert [b["code"] for b in other["blockers"] if b["node"] == STEP] == ["agent_not_available"], other
    assert other["warnings"] == [] and missing["warnings"] == [], (other, missing)
    assert theirs_name not in str(other) and theirs not in str(other["warnings"]), other
