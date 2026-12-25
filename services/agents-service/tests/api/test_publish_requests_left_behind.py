"""Publish requests left behind, by failure mode: an approve whose publish fails still reads approved, and can then be
neither approved again nor rejected; a publish that needs no review and fails leaves the new version live; deleting
a workflow that was never live, a skill or a guardrail leaves its request open; that open request later ships a
different workflow saved under the same id, also when it was left open by a
delete made before requests were withdrawn; another team's admin opens and decides the request of a deleted workflow,
skill or guardrail; and an approve beside a delete of the same workflow ends as a deadlock or leaves the request open
or approved with nothing live. Every case drives the real routes on PostgreSQL and SQL Server; only the agent graph
builder, the edge the runtime is given, is made to fail, and the race is forced by a row lock the test holds."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.store.agent_registry import AgentRegistry, publish_requests
from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_engine.store.tables import engine_definitions
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_store.dialect import locked
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.conftest import SEED, FakeGraphModels, emptied, started
from tests.engine.test_lifecycle import definition
from tests.engine.test_lifecycle_rights import TENANT, introspect, jwks, person
from tests.saves import save_agent

BUILDER_A = person("alf", "team_a", "builder")
ADMIN_A = person("ann", "team_a", "admin")
ADMIN_B = person("bea", "team_b", "admin")
DECISION_ROUTES = ("/v1/publish-requests/{id}/decision", "/reviews/{id}/decision")
SKILL = {
    "name": "Hardship request triage",
    "useWhen": "The customer says they cannot make a payment because of job loss, illness or another hardship.",
    "instructions": "Steps: confirm the customer, record the reason, offer the hardship form.",
}
RULE = {"name": "No investment advice", "topics": ["investment advice"], "message": "I can't give investment advice."}


class GraphBuildFailedError(RuntimeError):
    """The failure the agent graph builder is made to raise."""


def own_team(builder: str, admin: str) -> tuple[dict[str, str], dict[str, str]]:
    """A builder and an admin of a team no other case uses. SQL Server is not emptied between cases, so a case that
    compares a whole team list needs a team that holds only what it saved."""
    team = f"team_{uuid4().hex[:8]}"
    return person(builder, team, "builder"), person(admin, team, "admin")


def no_graph(agent_id: str) -> Any:
    raise GraphBuildFailedError(f"no graph for {agent_id}")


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
async def reviewed(url: str) -> AsyncIterator[tuple[AsyncClient, Any]]:
    """The app with every publish waiting in Reviews, and its runtime. The client answers a failed request with its
    500 instead of raising it into the test, so a test reads what the failure left behind."""
    engine: AsyncEngine = create_async_engine(url)
    settings = Settings(database_url=url, seed_dir=SEED, registry_auto_approve=False)
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents")),
    )
    try:
        if url.startswith("postgresql"):
            await emptied(engine)
        async with (
            started(engine, settings, FakeGraphModels(), auth=auth) as (app, _),
            AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as c,
        ):
            yield c, app.state.runtime
    finally:
        await engine.dispose()


def _data(r: Any, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()["data"]


async def decide(
    c: AsyncClient, request_id: str, decision: str, *, route: str = DECISION_ROUTES[0], by: dict[str, str] = ADMIN_A
) -> Any:
    """The owning team's admin decides; a reject or a return carries its reason."""
    body: dict[str, Any] = {"decision": decision}
    if decision != "approved":
        body["reason"] = "Not this week"
    return await c.post(route.format(id=request_id), json=body, headers=by)


async def request_of(c: AsyncClient, request_id: str, who: dict[str, str] = ADMIN_A) -> Any:
    return await c.get(f"/v1/publish-requests/{request_id}", headers=who)


async def serving(c: AsyncClient, agent_id: str) -> tuple[int | None, int | None]:
    """The version the agent names as published and the version chat serves."""
    named = _data(await c.get(f"/v1/agents/{agent_id}", headers=ADMIN_A))["publishedVersion"]
    chat = {a["id"]: a["version"] for a in _data(await c.get("/chat/agents", headers=ADMIN_A))}
    return named, chat.get(agent_id)


async def v2_waiting(c: AsyncClient) -> tuple[str, str]:
    """An agent of team A with v1 live and v2 waiting for review: (agent id, v2's request id)."""
    made = _data(await c.post("/v1/agents", json={"name": "Checker", "role": "Checks"}, headers=BUILDER_A), 201)
    agent_id = str(made["id"])
    ask = f"/v1/agents/{agent_id}/publish-requests"
    first = _data(await c.post(ask, json={"version": 1, "note": "go"}, headers=BUILDER_A), 201)
    assert _data(await decide(c, first["id"], "approved"))["status"] == "approved"
    saved = _data(await save_agent(c, agent_id, {"instructions": "Answer in one line."}, headers=BUILDER_A))
    assert (saved["version"], saved["publishedVersion"]) == (2, 1), saved
    second = _data(await c.post(ask, json={"version": 2, "note": "shorter"}, headers=BUILDER_A), 201)
    assert second["status"] == "pending", second
    assert await serving(c, agent_id) == (1, 1)
    return agent_id, str(second["id"])


async def failed_approve(
    c: AsyncClient, rt: Any, monkeypatch: pytest.MonkeyPatch, *, route: str = DECISION_ROUTES[0]
) -> tuple[str, str]:
    """v2's approval, sent while the graph builder raises and so failed; the builder works again after."""
    agent_id, request_id = await v2_waiting(c)
    with monkeypatch.context() as broken:
        broken.setattr(rt, "agent_graph", no_graph)
        failed = await decide(c, request_id, "approved", route=route)
    assert failed.status_code >= 400, failed.text
    return agent_id, request_id


@pytest.mark.parametrize("route", DECISION_ROUTES)
async def test_an_approve_whose_publish_fails_leaves_the_request_pending_and_v1_serving(
    reviewed: tuple[AsyncClient, Any], monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    c, rt = reviewed
    agent_id, request_id = await failed_approve(c, rt, monkeypatch, route=route)
    after = _data(await request_of(c, request_id))
    named, chat = await serving(c, agent_id)
    left = f"the failed approve left the request {after['status']}, v{named} named published and chat on v{chat}"
    assert after["status"] == "pending", left
    assert after["approvals"] == [], after
    assert (named, chat) == (1, 1), left


async def test_a_request_whose_publish_failed_is_approved_again_and_goes_live(
    reviewed: tuple[AsyncClient, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, rt = reviewed
    agent_id, request_id = await failed_approve(c, rt, monkeypatch)
    again = await decide(c, request_id, "approved")
    assert again.status_code == 200, again.text
    assert again.json()["data"]["status"] == "approved", again.text
    assert await serving(c, agent_id) == (2, 2)


async def test_a_request_whose_publish_failed_is_rejected_and_v1_keeps_serving(
    reviewed: tuple[AsyncClient, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, rt = reviewed
    agent_id, request_id = await failed_approve(c, rt, monkeypatch)
    rejected = await decide(c, request_id, "rejected")
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["data"]["status"] == "rejected", rejected.text
    assert _data(await request_of(c, request_id))["decisionReason"] == "Not this week"
    assert await serving(c, agent_id) == (1, 1)


async def test_a_pause_that_arrives_while_an_approve_is_under_way_still_holds_after_it(
    reviewed: tuple[AsyncClient, Any],
) -> None:
    """The approve is held at its request's row, which the test locks, so the pause is sent and answered while the
    approve is under way: after its checks and before it commits."""
    c, rt = reviewed
    engine: AsyncEngine = rt.db
    agent_id, request_id = await v2_waiting(c)
    reg = AgentRegistry(engine)
    with tenant_scope(TENANT):
        async with reg.tx() as held:
            # The whole row: SQL Server can answer a key column from an index and lock only that entry.
            mine = sa.select(publish_requests).where(publish_requests.c.id == request_id)
            assert [r.id for r in await held.execute(locked(mine, publish_requests))] == [request_id]
            approving = asyncio.create_task(decide(c, request_id, "approved"))
            assert await queued(engine, 1), "the approve waited on nothing, so the pause could not arrive during it"
            pause = c.post(f"/v1/agents/{agent_id}/paused", json={"paused": True}, headers=ADMIN_A)
            pausing = asyncio.create_task(pause)
            # The pause answers at once, or waits behind the approve on a lock the approve already took.
            assert await queued(engine, 2, or_done=pausing), "the pause neither answered nor waited"
    approved, paused = await asyncio.wait_for(asyncio.gather(approving, pausing), DONE_S)
    assert (approved.status_code, paused.status_code) == (200, 200), (approved.text, paused.text)
    agent = _data(await c.get(f"/v1/agents/{agent_id}", headers=ADMIN_A))
    named, chat = await serving(c, agent_id)
    ended = f"paused {agent['paused']}, v{named} named published, chat on v{chat}"
    assert (agent["paused"], named, chat) == (True, 2, None), ended
    _data(await c.post(f"/v1/agents/{agent_id}/paused", json={"paused": False}, headers=ADMIN_A))
    assert await serving(c, agent_id) == (2, 2)


async def workflow_waiting(
    c: AsyncClient, outcome: str = "small", *, by: dict[str, str] = BUILDER_A
) -> tuple[str, str]:
    """A workflow of the builder's team that was never live, waiting for review: (its delete path, its request
    id)."""
    wid = f"wf_{uuid4().hex[:8]}"
    _data(await c.post("/v1/workflows/definitions", json={"definition": definition(wid, outcome)}, headers=by), 201)
    asked = _data(await c.post(f"/v1/workflows/definitions/{wid}/publish-requests", json={}, headers=by), 201)
    assert asked["status"] == "pending", asked
    return f"/v1/workflows/definitions/{wid}", str(asked["id"])


async def skill_waiting(c: AsyncClient) -> tuple[str, str]:
    """A skill of team A no agent uses, waiting for review."""
    made = _data(await c.post("/v1/skills", json=SKILL, headers=BUILDER_A), 201)
    asked = _data(await c.post(f"/v1/skills/{made['id']}/publish-requests", json={"note": ""}, headers=BUILDER_A), 201)
    return f"/v1/skills/{made['id']}", str(asked["pendingReviewId"])


async def guardrail_waiting(c: AsyncClient) -> tuple[str, str]:
    """A guardrail of team A nothing pins, waiting for review."""
    made = _data(await c.post("/v1/guardrails", json=RULE, headers=BUILDER_A), 201)
    ask = f"/v1/guardrails/{made['id']}/publish-requests"
    asked = _data(await c.post(ask, json={"version": 1}, headers=BUILDER_A), 201)
    return f"/v1/guardrails/{made['id']}", str(asked["pendingRequestId"])


WAITING = {"workflow": workflow_waiting, "skill": skill_waiting, "guardrail": guardrail_waiting}


async def deleted(c: AsyncClient, path: str, *, by: dict[str, str] = ADMIN_A) -> None:
    gone = await c.delete(path, headers=by)
    assert gone.status_code == 204, gone.text


@pytest.mark.parametrize("kind", list(WAITING))
async def test_deleting_what_a_request_would_publish_withdraws_the_request(
    reviewed: tuple[AsyncClient, Any], kind: str
) -> None:
    c, _ = reviewed
    path, request_id = await WAITING[kind](c)
    assert _data(await request_of(c, request_id))["status"] == "pending"
    await deleted(c, path)
    after = await request_of(c, request_id)
    assert after.status_code == 200, f"the request of the deleted {kind} no longer opens: {after.text}"
    assert after.json()["data"]["status"] == "withdrawn", (
        f"the delete left the request {after.json()['data']['status']}"
    )
    for decision in ("approved", "rejected", "returned"):
        late = await decide(c, request_id, decision)
        assert (late.status_code, late.json()["error"]["code"]) == (409, "already_decided"), late.text


async def reopened(rt: Any, request_id: str, before: Any) -> None:
    """Puts the request back as a delete made before requests were withdrawn left it: waiting, as it was asked."""
    reg = AgentRegistry(rt.db)
    held = {
        "status": before.status,
        "decided_at": before.decided_at,
        "decided_by": before.decided_by,
        "decision_reason": before.decision_reason,
        "body": before.body,
        "team_id": before.team_id,
    }
    with tenant_scope(TENANT):
        async with reg.tx() as conn:
            done = await conn.execute(
                publish_requests.update().where(publish_requests.c.id == request_id).values(**held)
            )
        assert done.rowcount == 1, "the request row was not put back"
        assert (await reg.request(request_id)).status == "pending"


@pytest.mark.parametrize("left_open_by", ["nothing", "an_earlier_delete"])
async def test_an_old_request_does_not_publish_a_different_workflow_saved_under_its_id(
    reviewed: tuple[AsyncClient, Any], left_open_by: str
) -> None:
    c, rt = reviewed
    builder, admin = own_team("alf", "ann")
    path, request_id = await workflow_waiting(c, outcome="reviewed", by=builder)
    wid = path.rsplit("/", 1)[1]
    with tenant_scope(TENANT):
        before = await AgentRegistry(rt.db).request(request_id)
    await deleted(c, path, by=admin)
    if left_open_by == "an_earlier_delete":
        await reopened(rt, request_id, before)
    other = {"definition": definition(wid, outcome="never_reviewed")}
    assert _data(await c.post("/v1/workflows/definitions", json=other, headers=builder), 201)["version"] == 1
    # Nobody asked to publish the new workflow, so the Workflows list shows it as the draft its own page shows.
    page = {"page": 1, "pageSize": 50}
    listed = _data(await c.get("/v1/workflows/definitions", params=page, headers=builder))["data"]
    shown = {row["workflowId"]: row["status"] for row in listed}
    assert shown == {wid: "draft"}, f"the Workflows list shows the workflow nobody asked to publish as {shown}"

    late = await decide(c, request_id, "approved", by=admin)
    now = _data(await c.get(path, headers=builder))
    went = f"approving the old request answered {late.status_code} and left the workflow nobody reviewed {now['stage']}"
    # Refused as decided or stale, or not found when the request names no team and nobody may read it.
    assert late.status_code in (404, 409), went
    assert (now["liveVersion"], now["stage"]) == (None, "draft"), went
    kept = await request_of(c, request_id, admin)
    assert kept.status_code == 404 or kept.json()["data"]["status"] != "approved", kept.text


async def test_a_team_saving_under_a_deleted_workflows_id_neither_reads_nor_decides_its_old_request(
    reviewed: tuple[AsyncClient, Any],
) -> None:
    """Team A's request was left open by a delete made before requests were withdrawn, and another team then saves a
    workflow of its own under that id. The stored status is read because the request may be not found for everyone."""
    c, rt = reviewed
    builder_b, admin_b = own_team("bo", "bea")
    path, request_id = await workflow_waiting(c, outcome="reviewed")
    wid = path.rsplit("/", 1)[1]
    reg = AgentRegistry(rt.db)
    with tenant_scope(TENANT):
        before = await reg.request(request_id)
    await deleted(c, path)
    await reopened(rt, request_id, before)
    theirs = {"definition": definition(wid, outcome="team_b_never_reviewed")}
    assert _data(await c.post("/v1/workflows/definitions", json=theirs, headers=builder_b), 201)["version"] == 1

    opened = await request_of(c, request_id, admin_b)
    assert opened.status_code == 404, f"team B's admin opened team A's old request ({opened.status_code})"
    assert (await c.get(f"/reviews/{request_id}", headers=admin_b)).status_code == 404
    for view in ("open", "resolved"):
        listed = _data(await c.get("/reviews", params={"view": view, "page": 1, "pageSize": 50}, headers=admin_b))
        assert request_id not in {r["id"] for r in listed["data"]}, f"listed for team B under {view}"
    page = {"page": 1, "pageSize": 50}
    rows = _data(await c.get("/v1/workflows", params=page, headers=builder_b))["data"]
    asked = {row["id"]: row.get("pendingPublish") for row in rows}
    assert asked == {wid: None}, f"team B's Workflows list shows team A's request on its own workflow: {asked}"
    answers: list[int] = []
    for decision in ("approved", "rejected"):
        body = {"decision": decision, "reason": "Ours now"}
        sent = await c.post(f"/v1/publish-requests/{request_id}/decision", json=body, headers=admin_b)
        answers.append(sent.status_code)
    with tenant_scope(TENANT):
        stored = (await reg.request(request_id)).status
    now = _data(await c.get(path, headers=builder_b))
    ended = f"team B's approve and reject answered {answers}, the request is stored {stored}, workflow {now['stage']}"
    assert all(a in (403, 404) for a in answers), ended
    assert stored not in ("approved", "rejected"), ended
    assert (now["liveVersion"], now["stage"]) == (None, "draft"), ended


@pytest.mark.parametrize("kind", list(WAITING))
async def test_another_teams_admin_neither_opens_lists_nor_decides_the_request_of_a_deleted_record(
    reviewed: tuple[AsyncClient, Any], kind: str
) -> None:
    c, rt = reviewed
    path, request_id = await WAITING[kind](c)
    await deleted(c, path)
    opened = await request_of(c, request_id, ADMIN_B)
    assert opened.status_code == 404, f"team B's admin opened team A's request ({opened.status_code})"
    assert (await c.get(f"/reviews/{request_id}", headers=ADMIN_B)).status_code == 404
    for view in ("open", "resolved"):
        listed = _data(await c.get("/reviews", params={"view": view, "page": 1, "pageSize": 50}, headers=ADMIN_B))
        assert request_id not in {r["id"] for r in listed["data"]}, f"listed for team B under {view}"
    body = {"decision": "rejected", "reason": "Not ours"}
    theirs = await c.post(f"/v1/publish-requests/{request_id}/decision", json=body, headers=ADMIN_B)
    assert theirs.status_code in (403, 404), theirs.text
    # The owning team still opens it and reads what the delete wrote: not found above is the team rule, not a request
    # nobody can read, and team B's reject changed nothing. The stored status is only named in the failure.
    with tenant_scope(TENANT):
        stored = (await AgentRegistry(rt.db).request(request_id)).status
    mine = await request_of(c, request_id)
    after = f"team B's reject answered {theirs.status_code}, the request is stored {stored}, its team opens it as"
    assert mine.status_code == 200, f"{after} {mine.status_code}"
    assert mine.json()["data"]["status"] == "withdrawn", f"{after} {mine.json()['data']['status']}"


async def test_the_approved_request_of_a_deleted_workflow_no_team_owns_still_opens_and_reads_approved(
    reviewed: tuple[AsyncClient, Any],
) -> None:
    """A workflow no team owns is one every team sees, as a seeded one is; the test takes the team off a workflow it
    made, since no route makes one without a team."""
    c, rt = reviewed
    wid = f"wf_{uuid4().hex[:8]}"
    path = f"/v1/workflows/definitions/{wid}"
    _data(await c.post("/v1/workflows/definitions", json={"definition": definition(wid)}, headers=BUILDER_A), 201)
    t = engine_definitions
    with tenant_scope(TENANT):
        async with AgentRegistry(rt.db).tx() as conn:
            moved = await conn.execute(t.update().where(t.c.workflow_id == wid).values(team_id=None))
        assert moved.rowcount == 1, "the workflow's team was not taken off"
    asked = _data(await c.post(f"{path}/publish-requests", json={}, headers=BUILDER_A), 201)
    assert _data(await decide(c, asked["id"], "approved"))["status"] == "approved"
    await deleted(c, path)
    after = await request_of(c, asked["id"])
    assert after.status_code == 200, f"the approved request of the deleted workflow no longer opens: {after.text}"
    assert after.json()["data"]["status"] == "approved", after.text


async def test_a_stored_request_of_an_unknown_kind_does_not_stop_the_reviews_list(
    reviewed: tuple[AsyncClient, Any],
) -> None:
    c, rt = reviewed
    _, request_id = await workflow_waiting(c)
    p = publish_requests
    with tenant_scope(TENANT):
        async with AgentRegistry(rt.db).tx() as conn:
            mine = (await conn.execute(sa.select(p).where(p.c.id == request_id))).mappings().one()
            # A request as a later or earlier release of the service stored it: a kind this one has no reader for.
            other = {**mine, "id": "ZZP-1001", "kind": "retired_kind", "subject_id": "nothing", "team_id": ""}
            await conn.execute(p.insert().values(**other))
    listed = await c.get("/reviews", params={"view": "open", "page": 1, "pageSize": 50}, headers=ADMIN_A)
    assert listed.status_code == 200, f"the Reviews list answered {listed.status_code}: {listed.text[:300]}"
    assert request_id in {r["id"] for r in listed.json()["data"]["data"]}, "the team's own request is not listed"


# The sessions of this database now waiting on a lock another session holds.
LOCK_WAITS = {
    "postgresql": "select count(*) from pg_stat_activity "
    "where datname = current_database() and wait_event_type = 'Lock'",
    "mssql": "select count(*) from sys.dm_exec_requests where blocking_session_id <> 0 and database_id = db_id()",
}
# How long a started request is given to start waiting on a lock, and both to answer once the held row is let go.
QUEUED_S = 5
DONE_S = 30


async def queued(engine: AsyncEngine, at_least: int, *, or_done: asyncio.Task[Any] | None = None) -> bool:
    """Whether, within QUEUED_S, the database reports that many sessions waiting on a lock, or `or_done` finishes."""
    for _ in range(QUEUED_S * 50):
        if (or_done is not None and or_done.done()) or await lock_waits(engine) >= at_least:
            return True
        await asyncio.sleep(0.02)
    return False


async def lock_waits(engine: AsyncEngine) -> int:
    """One look on a connection of its own: PostgreSQL keeps a transaction's first reading of pg_stat_activity, so a
    second look in the same one never sees a session that started waiting after it."""
    async with engine.connect() as conn:
        return int((await conn.execute(sa.text(LOCK_WAITS[engine.dialect.name]))).scalar() or 0)


@pytest.mark.parametrize("first", ["approve", "delete"])
async def test_an_approve_beside_a_delete_of_the_same_workflow_leaves_no_open_request_and_no_deadlock(
    reviewed: tuple[AsyncClient, Any], first: str
) -> None:
    """The approve and the delete are both sent while the test holds the version's row, so each is waiting on a lock
    (the row, or one the other took on its way) before either may finish; `first` is the one sent first."""
    c, rt = reviewed
    engine: AsyncEngine = rt.db
    path, request_id = await workflow_waiting(c)
    wid = path.rsplit("/", 1)[1]
    t = engine_definitions
    send = {"approve": lambda: decide(c, request_id, "approved"), "delete": lambda: c.delete(path, headers=ADMIN_A)}
    second = "delete" if first == "approve" else "approve"
    # The pool's connections are opened first, so neither request is still connecting when it should be waiting.
    opened = [await engine.connect() for _ in range(4)]
    for connection in opened:
        await connection.close()
    with isolation.scope(TENANT, "team_a"):
        async with EngineTransactions(engine).tenant_tx() as held:
            # The whole row, as above.
            row = await held.execute(locked(sa.select(t).where(t.c.workflow_id == wid), t))
            assert [r.version for r in row] == [1]
            sent = {first: asyncio.create_task(send[first]())}
            assert await queued(engine, 1), f"the {first} waited on nothing"
            sent[second] = asyncio.create_task(send[second]())
            assert await queued(engine, 2), f"the {second} waited on nothing, so the two never met"
    # A deadlock the database ends is one request's 500, which the delete's 204 and the approve's answer below refuse.
    approve, delete = await asyncio.wait_for(asyncio.gather(sent["approve"], sent["delete"]), DONE_S)
    request = _data(await request_of(c, request_id))["status"]
    ended = f"approve {approve.status_code}, delete {delete.status_code}, request {request}"
    # The delete removes the workflow either way: a live one when the approve got there first.
    assert delete.status_code == 204, ended
    assert (await c.get(path, headers=ADMIN_A)).status_code == 404, ended
    if approve.status_code == 200:
        assert request == "approved", ended
    else:
        assert (approve.status_code in (404, 409), request) == (True, "withdrawn"), ended
