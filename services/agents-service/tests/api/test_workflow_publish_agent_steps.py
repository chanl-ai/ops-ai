"""Publishing a workflow checks its agent steps, by failure mode: a step naming another team's agent, an agent that does
not exist or one never published goes live and fails at its first run; the refusal differs between another team's
agent and an unknown one, which tells the publisher what other teams hold; a live, published agent of the team is
refused; or a paused agent of the team goes live, by a publish or by approving a review opened before the pause, and
its step fails every run. Every case drives the real routes on PostgreSQL and SQL Server."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.api.agent_registry import registry
from ops_agents.api.engine_lifecycle import definitions
from ops_agents.store.tenancy import tenant_scope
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
VIEWER_A = person("vic", "team_a", "viewer")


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
        async with started(engine, settings, FakeGraphModels(), auth=auth, checked=True) as (_, client):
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


async def test_a_step_naming_an_agent_never_published_is_refused(stack: AsyncClient) -> None:
    draft = await an_agent(stack, ADMIN_A, published=False)
    refusal((await publish_naming(stack, draft))[0])


async def test_a_step_naming_a_live_published_agent_of_the_team_publishes(stack: AsyncClient) -> None:
    c = stack
    mine = await an_agent(c, ADMIN_A)
    r, wid = await publish_naming(c, mine)
    assert r.status_code == 201, r.text
    preview = await preview_of(c, wid)
    assert [b for b in preview["blockers"] if b["node"] == STEP] == [], preview
    # A paused agent blocks rather than warns, so the preview carries no warnings list at all.
    assert "warnings" not in preview, preview


async def paused_message(c: AsyncClient, agent_id: str) -> str:
    """The words every paused-agent refusal uses: the publish, the preview and an approval alike."""
    name = _data(await c.get(f"/v1/agents/{agent_id}", headers=ADMIN_A))["name"]
    return f"{name} is paused. Resume it to publish."


def paused_refusal(r: Any, message: str) -> None:
    assert r.status_code == 409, r.text
    error = r.json()["error"]
    assert (error["code"], error["details"]["node"], error["message"]) == ("agent_paused", STEP, message), r.text


async def set_paused(c: AsyncClient, agent_id: str, paused: bool) -> None:
    _data(await c.post(f"/v1/agents/{agent_id}/paused", json={"paused": paused}, headers=ADMIN_A))


async def test_the_preview_blocks_on_the_step_whose_agent_of_the_team_is_paused(stack: AsyncClient) -> None:
    c = stack
    agent_id = await paused_agent(c, ADMIN_A)
    preview = await preview_of(c, await save_naming(c, agent_id))
    mine = [b for b in preview["blockers"] if b["node"] == STEP]
    assert [(b["level"], b["code"], b["field"], b["message"]) for b in mine] == [
        ("error", "agent_paused", "agent", await paused_message(c, agent_id))
    ], preview
    assert "warnings" not in preview, preview


async def live_with_a_copy(c: AsyncClient, agent_id: str) -> tuple[str, dict[str, Any]]:
    """A workflow live on `agent_id` with a working copy saved over it; the copy's save base."""
    _, wid = await publish_naming(c, agent_id)
    view = _data(await c.get(f"/v1/workflows/definitions/{wid}", headers=BUILDER_A))
    d = summary_on(agent_id) | {"id": wid, "name": "Customer summary, reworded"}
    body = {"definition": d, "baseVersion": view["saveBase"]["version"], "baseDigest": view["saveBase"]["digest"]}
    saved = _data(await c.put(f"/v1/workflows/definitions/{wid}/working-copy", json=body, headers=BUILDER_A))
    return wid, saved["saveBase"]


async def test_a_paused_agent_refuses_the_publish_keeping_the_copy_and_it_publishes_once_resumed(
    stack: AsyncClient,
) -> None:
    c = stack
    agent_id = await an_agent(c, ADMIN_A)
    wid, base = await live_with_a_copy(c, agent_id)
    await set_paused(c, agent_id, True)
    ask = {"baseVersion": base["version"], "baseDigest": base["digest"], "note": "publish"}
    url = f"/v1/workflows/definitions/{wid}/publish-requests"
    paused_refusal(await c.post(url, json=ask, headers=BUILDER_A), await paused_message(c, agent_id))
    kept = _data(await c.get(f"/v1/workflows/definitions/{wid}", headers=BUILDER_A))
    assert [v["version"] for v in kept["versions"]] == [1], kept["versions"]
    assert kept["workingCopy"] is not None and kept["saveBase"] == base, kept
    await set_paused(c, agent_id, False)
    made = await c.post(url, json=ask, headers=BUILDER_A)
    assert made.status_code == 201, made.text
    after = _data(await c.get(f"/v1/workflows/definitions/{wid}", headers=BUILDER_A))
    assert [v["version"] for v in after["versions"]] == [1, 2], after["versions"]


async def test_another_teams_paused_agent_stays_the_same_refusal_as_an_unknown_one(stack: AsyncClient) -> None:
    c = stack
    theirs = await paused_agent(c, ADMIN_B)
    theirs_name = _data(await c.get(f"/v1/agents/{theirs}", headers=ADMIN_B))["name"]
    other = await preview_of(c, await save_naming(c, theirs))
    # agent_paused would tell the publisher that another team's agent exists and is paused.
    assert [b["code"] for b in other["blockers"] if b["node"] == STEP] == ["agent_not_available"], other
    assert theirs_name not in str(other) and "paused" not in str(other), other
    refusal((await publish_naming(c, theirs))[0])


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
        async with started(engine, settings, FakeGraphModels(), auth=auth, checked=True) as (app, client):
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


async def test_approving_an_open_review_while_its_agent_is_paused_is_refused_and_approves_once_resumed(
    reviewed: tuple[AsyncClient, Any],
) -> None:
    c, rt = reviewed
    agent_id = await an_agent(c, ADMIN_A)
    wid, request_id = await review_waiting(c, rt, agent_id)
    await set_paused(c, agent_id, True)
    paused_refusal(await decide(c, request_id, "approved"), await paused_message(c, agent_id))
    held = _data(await c.get(f"/v1/workflows/definitions/{wid}", headers=BUILDER_A))
    assert held["liveVersion"] is None, held
    assert _data(await c.get(f"/v1/publish-requests/{request_id}", headers=ADMIN_A))["status"] == "pending"
    await set_paused(c, agent_id, False)
    _data(await decide(c, request_id, "approved"))
    assert _data(await c.get(f"/v1/workflows/definitions/{wid}", headers=BUILDER_A))["liveVersion"] == 1


@pytest.mark.parametrize("decision", ["rejected", "returned"])
async def test_an_open_review_can_still_be_turned_down_while_its_agent_is_paused(
    reviewed: tuple[AsyncClient, Any], decision: str
) -> None:
    c, rt = reviewed
    agent_id = await an_agent(c, ADMIN_A)
    wid, request_id = await review_waiting(c, rt, agent_id)
    await set_paused(c, agent_id, True)
    assert _data(await decide(c, request_id, decision))["status"] == decision
    assert _data(await c.get(f"/v1/workflows/definitions/{wid}", headers=BUILDER_A))["liveVersion"] is None


async def ownerless_draft(rt: Any, agent_id: str) -> str:
    """A saved workflow no team owns (as the dev seed stores its workflows) whose step `summarise` runs `agent_id`."""
    wid = f"seeded_{uuid4().hex[:8]}"
    d = summary_on(agent_id) | {"id": wid, "name": "Seeded summary"}
    with tenant_scope("local"):
        await definitions(rt).publish(
            wid, name="Seeded summary", definition=d, digest=wid.ljust(64, "s"), now="n", by="seed"
        )
    return wid


def unavailable_without_paused(r: Any) -> None:
    refusal(r)
    assert "paused" not in r.text.lower(), r.text


async def test_an_ownerless_workflow_naming_another_teams_paused_agent_is_refused_as_an_unknown_agent(
    reviewed: tuple[AsyncClient, Any],
) -> None:
    c, rt = reviewed
    theirs = await an_agent(c, ADMIN_B)
    _data(await c.post(f"/v1/agents/{theirs}/paused", json={"paused": True}, headers=ADMIN_B))
    wid = await ownerless_draft(rt, theirs)
    preview = await c.get(f"/v1/workflows/definitions/{wid}/publish-preview", headers=ADMIN_A)
    mine = [b for b in _data(preview)["blockers"] if b["node"] == STEP]
    assert [b["code"] for b in mine] == ["agent_not_available"], preview.text
    assert "paused" not in preview.text.lower(), preview.text
    unavailable_without_paused(
        await c.post(f"/v1/workflows/definitions/{wid}/publish-requests", json={}, headers=ADMIN_A)
    )


async def test_approving_a_review_whose_other_team_agent_was_paused_since_is_refused_as_unavailable(
    reviewed: tuple[AsyncClient, Any],
) -> None:
    c, rt = reviewed
    theirs = await an_agent(c, ADMIN_B)
    wid = await ownerless_draft(rt, theirs)
    rt.settings = rt.settings.model_copy(update={"registry_auto_approve": False})
    asked = _data(await c.post(f"/v1/workflows/definitions/{wid}/publish-requests", json={}, headers=ADMIN_A), 201)
    assert asked["status"] == "pending", asked
    _data(await c.post(f"/v1/agents/{theirs}/paused", json={"paused": True}, headers=ADMIN_B))
    unavailable_without_paused(await decide(c, str(asked["id"]), "approved"))
    assert _data(await c.get(f"/v1/publish-requests/{asked['id']}", headers=ADMIN_A))["status"] == "pending"
    assert _data(await c.get(f"/v1/workflows/definitions/{wid}", headers=ADMIN_A))["liveVersion"] is None


def not_their_review(r: Any) -> None:
    """The answer a decision gets from an admin of a team that does not own what the request ships."""
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", r.text


async def still_waiting(c: AsyncClient, wid: str, request_id: str) -> None:
    assert _data(await c.get(f"/v1/publish-requests/{request_id}", headers=ADMIN_A))["status"] == "pending"
    assert _data(await c.get(f"/v1/workflows/definitions/{wid}", headers=BUILDER_A))["liveVersion"] is None


@pytest.mark.parametrize(
    "route",
    [
        "/v1/publish-requests/{id}/decision",
        "/reviews/{id}/decision",
        "/v1/guardrails/gr_any/publish-requests/{id}/decision",
    ],
)
async def test_a_request_of_another_team_is_not_found_like_an_id_no_request_has(
    reviewed: tuple[AsyncClient, Any], route: str
) -> None:
    c, rt = reviewed
    wid, theirs = await review_waiting(c, rt, await an_agent(c, ADMIN_A))
    unknown = f"WFP-{uuid4().hex[:8]}"

    async def answer(request_id: str, who: dict[str, str]) -> tuple[int, str]:
        r = await c.post(route.format(id=request_id), json={"decision": "approved"}, headers=who)
        error = {k: v for k, v in r.json()["error"].items() if k != "requestId"}
        return r.status_code, str(error).replace(request_id, "<id>")

    missing = await answer(unknown, ADMIN_B)
    assert missing[0] == 404 and "Publish request <id>" in missing[1], missing
    assert await answer(theirs, ADMIN_B) == missing
    # Someone of the owning team opens the request, so they are told what they lack.
    assert (await answer(theirs, VIEWER_A))[0] == 403
    await still_waiting(c, wid, theirs)


async def test_a_stored_tool_access_request_of_another_team_is_not_found(reviewed: tuple[AsyncClient, Any]) -> None:
    c, rt = reviewed
    with tenant_scope("local"):
        stored = await registry(rt).open_request(
            "tool_access",
            f"grant_{uuid4().hex[:8]}",
            1,
            note="",
            by="alf",
            body={"deciderTeam": "team_a"},
            approved=False,
        )
    not_their_review(await decide(c, stored.id, "approved", ADMIN_B))
    # Its own team is told where it is decided.
    mine = await decide(c, stored.id, "approved")
    assert (mine.status_code, mine.json()["error"]["code"]) == (409, "decided_in_workflow"), mine.text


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
