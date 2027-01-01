"""Publishes that need no review, and what happens beside them: one whose graph build fails changes nothing, so the
version before it stays live and the new one stays a draft to publish again; one of any kind that the database refuses
leaves no request behind and can be sent again; an app turned on that the database refuses leaves no draft of the
team's assistant and can be turned on again; a paused agent whose build fails on resume stays paused; two agents
published at the same moment both go live, each under its own request number; a publish beside a save of the same
record, and an approval beside a delete, both end; a publish takes the version that was checked; a resume
and an app turned on say when the agent's settings cannot be read, and pages that list such an agent show every row;
a resume beside a publish serves the version that went live; and a draft saved while an app is turned on or a seed
changes the agent is kept. The cases drive the real
routes on PostgreSQL and SQL Server; only the edges are made to fail, the agent graph builder the runtime is given and
one database statement, and the two writes are made to meet by row locks the test holds."""

from __future__ import annotations

import asyncio
import contextvars
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.util import await_only

from ops_agents.api.agent_registry import seed_agent_version
from ops_agents.store.agent_registry import (
    AgentRegistry,
    hold_pins,
    publish_requests,
    registry_agent_versions,
    registry_agents,
)
from ops_agents.store.team_defaults import TeamDefaults
from ops_agents.store.tenancy import tenant_scope
from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from ops_store.dialect import locked
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema
from tests.api.test_publish_requests_left_behind import RULE, SKILL, own_team
from tests.api.test_team_assistant_app_tools import Directory, give
from tests.api.test_widget_registry import LIMIT_CARD
from tests.conftest import SEED, FakeGraphModels, empty_engine, started
from tests.engine.test_lifecycle import definition
from tests.engine.test_lifecycle_rights import TENANT, introspect, jwks, person
from tests.saves import save_agent, save_skill_draft

BUILDER_A = person("alf", "team_a", "builder")
ADMIN_A = person("ann", "team_a", "admin")


class GraphBuildFailedError(RuntimeError):
    """The failure the agent graph builder is made to raise."""


def no_graph(agent_id: str) -> Any:
    raise GraphBuildFailedError(f"no graph for {agent_id}")


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    """Each database starts the file empty and keeps what every case leaves, so a case that depends on another's rows
    fails on PostgreSQL as it does on SQL Server. A case therefore makes names of its own, or a team of its own."""
    if request.param == "postgresql":
        found = str(request.getfixturevalue("database_url"))

        async def empty() -> None:
            async with empty_engine(found):
                pass

        asyncio.run(empty())
        yield found
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as ms:
        if ms is None:
            pytest.skip(NO_SQL_SERVER)
        yield ms


@pytest.fixture
async def unreviewed(url: str) -> AsyncIterator[tuple[AsyncClient, Any]]:
    """The app with every publish going live on its request, and its runtime. The client answers a failed request
    with its 500 instead of raising it into the test, so the test reads what the failure left behind."""
    engine: AsyncEngine = create_async_engine(url)
    settings = Settings(database_url=url, seed_dir=SEED, registry_auto_approve=True)
    auth = Auth(
        Identity(audience="agents", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(audience="agents", verifiers=service_verifiers(settings, "agents")),
    )
    try:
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


async def serving(c: AsyncClient, agent_id: str, by: dict[str, str] = ADMIN_A) -> tuple[int | None, int | None]:
    """The version the agent names as published and the version chat serves."""
    named = _data(await c.get(f"/v1/agents/{agent_id}", headers=by))["publishedVersion"]
    chat = {a["id"]: a["version"] for a in _data(await c.get("/chat/agents", headers=by))}
    return named, chat.get(agent_id)


async def test_a_publish_that_needs_no_review_and_fails_leaves_v1_serving_and_v2_a_draft_to_publish_again(
    unreviewed: tuple[AsyncClient, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, rt = unreviewed
    made = _data(await c.post("/v1/agents", json={"name": "Checker", "role": "Checks"}, headers=BUILDER_A), 201)
    agent_id = str(made["id"])
    ask = f"/v1/agents/{agent_id}/publish-requests"
    first = _data(await c.post(ask, json={"version": 1, "note": "go"}, headers=BUILDER_A), 201)
    assert first["status"] == "approved", first
    saved = _data(await save_agent(c, agent_id, {"instructions": "Answer in one line."}, headers=BUILDER_A))
    assert (saved["version"], saved["publishedVersion"]) == (2, 1), saved

    with monkeypatch.context() as broken:
        broken.setattr(rt, "agent_graph", no_graph)
        failed = await c.post(ask, json={"version": 2, "note": "shorter"}, headers=BUILDER_A)
    assert failed.status_code >= 400, failed.text
    named, chat = await serving(c, agent_id)
    versions = _data(await c.get(f"/v1/agents/{agent_id}/versions", headers=ADMIN_A))
    states = [(v["version"], v["state"]) for v in versions]
    left = f"the failed publish left v{named} named published, chat on v{chat} and the versions {states}"
    assert (named, chat, states) == (1, 1, [(2, "draft"), (1, "published")]), left
    again = await c.post(ask, json={"version": 2, "note": "shorter"}, headers=BUILDER_A)
    assert (again.status_code, again.json().get("data", {}).get("status")) == (201, "approved"), again.text
    assert await serving(c, agent_id) == (2, 2)


async def draft_of(c: AsyncClient, kind: str, ending: str = "") -> tuple[str, str, dict[str, Any]]:
    """A new draft of `kind`, saved by the builder: (its id, its publish route, the body that publishes it). Its name
    ends in `ending`, or in letters no other draft has."""
    ending = ending or uuid4().hex[:8]

    async def made(path: str, body: dict[str, Any]) -> Any:
        return _data(await c.post(path, json=body, headers=BUILDER_A), 201)

    if kind == "agent":
        found = str((await made("/v1/agents", {"name": f"Refused {ending}", "role": "Checks"}))["id"])
        return found, f"/v1/agents/{found}/publish-requests", {"version": 1}
    if kind == "workflow":
        await made("/v1/workflows/definitions", {"definition": definition("wf_refused", "small")})
        return "wf_refused", "/v1/workflows/definitions/wf_refused/publish-requests", {}
    if kind == "graph_workflow":
        new = {"name": "Hold check", "trigger": "Manual", "template": "blank"}
        found = str((await made("/v1/workflows", new))["id"])
        graph = _data(await c.get(f"/v1/workflows/{found}", headers=BUILDER_A))["draft"]["graph"]
        return found, f"/v1/workflows/{found}/publish-requests", {"graph": graph}
    if kind == "guardrail":
        found = str((await made("/v1/guardrails", {**RULE, "name": f"{RULE['name']} {ending}"}))["id"])
        return found, f"/v1/guardrails/{found}/publish-requests", {"version": 1}
    if kind == "skill":
        found = str((await made("/v1/skills", {**SKILL, "name": f"{SKILL['name']} {ending}"}))["id"])
        return found, f"/v1/skills/{found}/publish-requests", {"note": ""}
    found = str((await made("/v1/widgets", {**LIMIT_CARD, "name": f"{LIMIT_CARD['name']} {ending}"}))["widgetId"])
    return found, f"/v1/widgets/{found}/publish-requests", {}


class DatabaseRefusedError(RuntimeError):
    """The failure the database is made to answer with."""


# The last row each ending writes: a publish its record, a change held for review its request.
LAST_ROW = {"published": ("outbox", "Published "), "in_review": ("publish_requests", "")}


@contextmanager
def last_row_refused(engine: AsyncEngine, ending: str = "published") -> Generator[list[str]]:
    """The database refuses the last row that `ending` writes; yields the statements it refused."""
    table, naming = LAST_ROW[ending]
    refused: list[str] = []

    def refuse(_c: Any, _cursor: Any, statement: str, parameters: Any, _context: Any, _many: bool) -> None:
        if statement.startswith("INSERT INTO") and table in statement and naming in str(parameters):
            refused.append(statement)
            raise DatabaseRefusedError(f"the row in {table} was refused")

    event.listen(engine.sync_engine, "before_cursor_execute", refuse)
    try:
        yield refused
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", refuse)


@pytest.mark.parametrize("kind", ["agent", "workflow", "graph_workflow", "guardrail", "skill", "widget"])
async def test_a_publish_the_database_refuses_leaves_no_request_and_can_be_sent_again(
    unreviewed: tuple[AsyncClient, Any], kind: str
) -> None:
    c, rt = unreviewed
    found, ask, body = await draft_of(c, kind)
    with last_row_refused(rt.db) as refused:
        failed = await c.post(ask, json=body, headers=BUILDER_A)
    assert failed.status_code == 500 and refused, (failed.text, refused)
    asked = sa.select(publish_requests.c.id, publish_requests.c.status).where(publish_requests.c.subject_id == found)
    with tenant_scope(TENANT):
        async with AgentRegistry(rt.db).tx() as conn:
            left = [tuple(r) for r in (await conn.execute(asked)).all()]
    assert left == [], f"the failed publish left its request behind: {left}"
    again = await c.post(ask, json=body, headers=BUILDER_A)
    assert again.status_code == 201, again.text


@pytest.mark.parametrize(("ending", "state"), [("published", "given"), ("in_review", "in_review")])
async def test_an_app_turned_on_that_the_database_refuses_leaves_no_draft_and_can_be_turned_on_again(
    unreviewed: tuple[AsyncClient, Any], ending: str, state: str
) -> None:
    c, rt = unreviewed
    _, admin = own_team("alf", "ann")
    rt.tool_directory = Directory()
    rt.settings = rt.settings.model_copy(update={"registry_auto_approve": ending == "published"})
    chat = _data(await c.post("/v1/chat/threads", json={"kbIds": []}, headers=admin), 201)
    assistant = str(chat["agentId"])
    with last_row_refused(rt.db, ending) as refused:
        failed = await give(c, admin)
    assert failed.status_code == 500 and refused, (failed.text, refused)
    versions = _data(await c.get(f"/v1/agents/{assistant}/versions", headers=admin))
    states = [(v["version"], v["state"]) for v in versions]
    assert states == [(1, "published")], f"the failed turn-on left the versions {states}"
    assert await serving(c, assistant, admin) == (1, 1)
    assert _data(await give(c, admin))["state"] == state


async def test_a_resume_whose_build_fails_leaves_the_agent_paused(
    unreviewed: tuple[AsyncClient, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, rt = unreviewed
    made = _data(await c.post("/v1/agents", json={"name": "Rester", "role": "Checks"}, headers=BUILDER_A), 201)
    agent_id = str(made["id"])
    ask = {"version": 1, "note": "go"}
    _data(await c.post(f"/v1/agents/{agent_id}/publish-requests", json=ask, headers=BUILDER_A), 201)
    _data(await c.post(f"/v1/agents/{agent_id}/paused", json={"paused": True}, headers=BUILDER_A))
    with monkeypatch.context() as broken:
        broken.setattr(rt, "agent_graph", no_graph)
        failed = await c.post(f"/v1/agents/{agent_id}/paused", json={"paused": False}, headers=BUILDER_A)
    assert failed.status_code >= 400, failed.text
    agent = _data(await c.get(f"/v1/agents/{agent_id}", headers=ADMIN_A))
    assert (agent["paused"], await serving(c, agent_id)) == (True, (1, None)), agent
    _data(await c.post(f"/v1/agents/{agent_id}/paused", json={"paused": False}, headers=BUILDER_A))
    assert await serving(c, agent_id) == (1, 1)


# Stored settings that cannot be read: a fragment without its text, and a list where the settings belong.
UNREADABLE: list[Any] = [{"fragments": [{}]}, []]


async def damage(rt: Any, agent_id: str, stored: Any) -> None:
    """Every version of the agent holds `stored` as its settings."""
    v = registry_agent_versions
    with tenant_scope(TENANT):
        async with AgentRegistry(rt.db).tx() as conn:
            await conn.execute(v.update().where(v.c.agent_id == agent_id).values(spec=stored))


@pytest.mark.parametrize("stored", UNREADABLE, ids=["a field", "not an object"])
async def test_a_resume_and_an_app_turned_on_say_that_the_agents_settings_cannot_be_read(
    unreviewed: tuple[AsyncClient, Any], stored: Any
) -> None:
    c, rt = unreviewed
    rt.tool_directory = Directory()
    agent_id, ask, body = await draft_of(c, "agent")
    _data(await c.post(ask, json=body, headers=BUILDER_A), 201)
    _data(await c.post(f"/v1/agents/{agent_id}/paused", json={"paused": True}, headers=BUILDER_A))
    with tenant_scope(TENANT):
        await TeamDefaults(rt.db).set_agent("team_a", agent_id, by="test")
    await damage(rt, agent_id, stored)
    resumed = await c.post(f"/v1/agents/{agent_id}/paused", json={"paused": False}, headers=BUILDER_A)
    for answer in (resumed, await give(c, ADMIN_A)):
        assert (answer.status_code, answer.json()["error"]["code"]) == (409, "agent_unreadable"), answer.text
    with tenant_scope(TENANT):
        row = await AgentRegistry(rt.db).row(agent_id)
    assert (row.paused, row.version) == (True, 1), row


@pytest.mark.parametrize("stored", UNREADABLE, ids=["a field", "not an object"])
async def test_the_pages_that_list_an_agent_whose_settings_cannot_be_read_show_every_row(
    unreviewed: tuple[AsyncClient, Any], stored: Any
) -> None:
    c, rt = unreviewed
    own = uuid4().hex[:8]
    bad, ask, body = await draft_of(c, "agent", f"bad {own}")
    _data(await c.post(ask, json=body, headers=BUILDER_A), 201)
    good, ask, body = await draft_of(c, "agent", f"good {own}")
    _data(await c.post(ask, json=body, headers=BUILDER_A), 201)
    rule, _, _ = await draft_of(c, "guardrail")
    skill, _, _ = await draft_of(c, "skill")
    with tenant_scope(TENANT):
        async with AgentRegistry(rt.db).tx() as conn:
            await hold_pins(conn, bad, "team_a", [{"skillId": skill, "version": 1}])
    pins = {"guardrailPins": [{"guardrailId": rule}]}
    await damage(rt, bad, {**stored, **pins} if isinstance(stored, dict) else stored)

    slug, name = f"refused-bad-{own}", f"Refused good {own}"
    listed = _data(await c.get("/v1/agents", headers=ADMIN_A))
    names = {a["id"]: a["name"] for a in listed["data"]}
    assert (names[bad], names[good]) == (slug, name), names
    opened = await c.get(f"/v1/agents/{bad}", headers=ADMIN_A)
    assert (opened.status_code, opened.json()["error"]["code"]) == (409, "agent_unreadable"), opened.text
    _data(await c.get(f"/v1/agents/{good}", headers=ADMIN_A))
    reviews = (await c.get("/reviews?view=resolved", headers=ADMIN_A)).text
    assert name in reviews and slug in reviews, reviews
    shown = _data(await c.get(f"/v1/guardrails/{rule}", headers=ADMIN_A))
    assert shown["usedBy"] == ([slug] if isinstance(stored, dict) else []), shown
    _data(await c.get("/v1/guardrails", headers=ADMIN_A))
    shown = _data(await c.get(f"/v1/skills/{skill}", headers=ADMIN_A))
    assert [u["agentName"] for u in shown["usage"]] == [slug], shown


# The sessions of this database now waiting on a lock another session holds.
LOCK_WAITS = {
    "postgresql": "select count(*) from pg_stat_activity "
    "where datname = current_database() and wait_event_type = 'Lock'",
    "mssql": "select count(*) from sys.dm_exec_requests where blocking_session_id <> 0 and database_id = db_id()",
}
# How long both publishes are given to start waiting on a lock, and to answer once the held rows are let go.
QUEUED_S = 5
DONE_S = 30


async def queued(engine: AsyncEngine, at_least: int) -> bool:
    """Whether, within QUEUED_S, the database reports that many sessions waiting on a lock."""
    query = sa.text(LOCK_WAITS[engine.dialect.name])
    async with engine.connect() as conn:
        for _ in range(QUEUED_S * 50):
            if int((await conn.execute(query)).scalar() or 0) >= at_least:
                return True
            await asyncio.sleep(0.02)
    return False


async def test_two_agents_published_without_review_at_the_same_moment_both_go_live_under_their_own_request(
    unreviewed: tuple[AsyncClient, Any],
) -> None:
    """Both publishes are sent while the test holds the two agents' rows, so each is waiting on its row before either
    may go on; letting the rows go releases them together."""
    c, rt = unreviewed
    engine: AsyncEngine = rt.db
    ids = [
        str(_data(await c.post("/v1/agents", json={"name": name, "role": "Checks"}, headers=BUILDER_A), 201)["id"])
        for name in ("Checker one", "Checker two")
    ]
    # The pool's connections are opened first, so neither publish is still connecting when it should be waiting.
    opened = [await engine.connect() for _ in range(4)]
    for connection in opened:
        await connection.close()
    t = registry_agents
    with tenant_scope(TENANT):
        async with AgentRegistry(engine).tx() as held:
            # The whole rows: SQL Server can answer a key column from an index and lock only that entry.
            rows = await held.execute(locked(sa.select(t).where(t.c.id.in_(ids)), t))
            assert sorted(r.id for r in rows) == sorted(ids)
            sent = [
                asyncio.create_task(
                    c.post(f"/v1/agents/{i}/publish-requests", json={"version": 1, "note": "go"}, headers=BUILDER_A)
                )
                for i in ids
            ]
            assert await queued(engine, 2), "the two publishes did not both wait on their agent's row, so never met"
    answers = await asyncio.wait_for(asyncio.gather(*sent), DONE_S)
    made = [a.json().get("data", {}) for a in answers]
    assert [(a.status_code, m.get("status")) for a, m in zip(answers, made, strict=True)] == [(201, "approved")] * 2, [
        a.text for a in answers
    ]
    assert len({m["id"] for m in made}) == 2, f"both publishes were given one request number: {made}"
    assert [await serving(c, i) for i in ids] == [(1, 1), (1, 1)]


Send = Callable[[], Awaitable[Any]]
# More writes and row locks than a publish or an approval makes: the gaps are tried until one is past its last.
MOST_GAPS = 20


async def settled(engine: AsyncEngine, started: asyncio.Task[Any]) -> None:
    """Returns once `started` has answered or waits on a lock, or after QUEUED_S. Each look has a connection of its
    own: PostgreSQL keeps a transaction's first reading of pg_stat_activity."""
    for _ in range(QUEUED_S * 50):
        async with engine.connect() as conn:
            waiting = int((await conn.execute(sa.text(LOCK_WAITS[engine.dialect.name]))).scalar() or 0)
        if started.done() or waiting:
            return
        await asyncio.sleep(0.02)


async def crossed(engine: AsyncEngine, gap: int, first: Send, second: Send) -> tuple[Any, Any] | None:
    """Both answers when `second` is sent just before the `gap`th write or row lock `first` makes on a registry table,
    and has answered or waits on a lock before `first` goes on; None when `first` makes fewer."""
    outside = contextvars.copy_context()
    seen = 0
    sent: list[asyncio.Task[Any]] = []

    async def other() -> Any:
        return await second()

    def before(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        nonlocal seen
        mine = "registry_" in statement or "publish_requests" in statement
        if (
            sent
            or not mine
            or (statement.startswith("SELECT") and not ("FOR UPDATE" in statement or "UPDLOCK" in statement))
        ):
            return
        seen += 1
        if seen == gap:
            sent.append(asyncio.get_running_loop().create_task(other(), context=outside))
            await_only(settled(engine, sent[0]))

    event.listen(engine.sync_engine, "before_cursor_execute", before)
    try:
        answer = await asyncio.wait_for(first(), DONE_S)
        return (answer, await asyncio.wait_for(sent[0], DONE_S)) if sent else None
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before)


def save_of(c: AsyncClient, kind: str, found: str) -> Send:
    """A builder's save of the draft `found`."""
    if kind == "agent":
        return lambda: save_agent(c, found, {"instructions": "Answer in one line."}, headers=BUILDER_A)
    if kind == "skill":
        return lambda: save_skill_draft(c, found, {"instructions": "Steps: confirm the customer."}, headers=BUILDER_A)
    if kind == "guardrail":
        new: dict[str, Any] = {"message": "Ask a licensed adviser."}
        return lambda: c.patch(f"/v1/guardrails/{found}", json=new, headers=BUILDER_A)
    worded = {**LIMIT_CARD, "useWhen": "The person asks for a wire limit."}
    return lambda: c.patch(f"/v1/widgets/{found}", json=worded, headers=BUILDER_A)


@pytest.mark.parametrize(
    ("kind", "writer", "beside"),
    [
        ("agent", "publish", "save"),
        ("skill", "publish", "save"),
        ("guardrail", "publish", "save"),
        ("widget", "publish", "save"),
        ("agent", "approve", "delete"),
        ("skill", "approve", "delete"),
        ("guardrail", "approve", "delete"),
    ],
)
async def test_a_publish_beside_another_write_to_the_same_record_ends_neither_as_a_deadlock(
    unreviewed: tuple[AsyncClient, Any], kind: str, writer: str, beside: str
) -> None:
    """The other write is sent at each write and row lock of the first in turn, so the test names no step of it."""
    c, rt = unreviewed
    rt.settings = rt.settings.model_copy(update={"registry_auto_approve": writer == "publish"})
    ended: dict[int, tuple[int, int]] = {}
    for gap in range(1, MOST_GAPS):
        found, ask, body = await draft_of(c, kind)
        first: Send = partial(c.post, ask, json=body, headers=BUILDER_A)
        if writer == "approve":
            asked = _data(await first(), 201)
            waiting = asked.get("pendingReviewId") or asked.get("pendingRequestId") or asked["id"]
            decision = f"/v1/publish-requests/{waiting}/decision"
            first = partial(c.post, decision, json={"decision": "approved"}, headers=ADMIN_A)
        gone: Send = partial(c.delete, ask.removesuffix("/publish-requests"), headers=ADMIN_A)
        answers = await crossed(rt.db, gap, first, save_of(c, kind, found) if beside == "save" else gone)
        if answers is None:
            break
        ended[gap] = (answers[0].status_code, answers[1].status_code)
    assert ended, f"the {writer} made no write, so the two never met"
    assert all(a < 500 and b < 500 for a, b in ended.values()), f"by gap, the {writer} and the {beside}: {ended}"


VERSIONED = ["agent", "skill", "guardrail", "widget"]


@pytest.mark.parametrize("reviewed", [False, True], ids=["published", "sent for review"])
@pytest.mark.parametrize("kind", VERSIONED)
async def test_a_publish_takes_the_version_that_was_checked(
    unreviewed: tuple[AsyncClient, Any], kind: str, reviewed: bool
) -> None:
    """A save is sent just before the publish's first write or row lock, which comes after its checks."""
    c, rt = unreviewed
    rt.settings = rt.settings.model_copy(update={"registry_auto_approve": not reviewed})
    found, ask, body = await draft_of(c, kind)
    send: Send = partial(c.post, ask, json=body, headers=BUILDER_A)
    answers = await crossed(rt.db, 1, send, save_of(c, kind, found))
    assert answers is not None, "the publish made no write, so the two never met"
    published, saved = answers
    assert saved.status_code == 200, saved.text
    assert (published.status_code, published.json().get("error", {}).get("code")) == (409, "stale_base"), published.text
    assert (await send()).status_code == 201


@pytest.mark.parametrize("kind", VERSIONED)
async def test_a_version_sent_for_review_stays_as_it_was_sent(unreviewed: tuple[AsyncClient, Any], kind: str) -> None:
    """The version is sent for review just before the first write or row lock of a save."""
    c, rt = unreviewed
    rt.settings = rt.settings.model_copy(update={"registry_auto_approve": False})
    found, ask, body = await draft_of(c, kind)
    answers = await crossed(rt.db, 1, save_of(c, kind, found), partial(c.post, ask, json=body, headers=BUILDER_A))
    assert answers is not None, "the save made no write, so the two never met"
    saved, sent = answers
    assert sent.status_code == 201, sent.text
    if saved.status_code == 200:  # an agent or a guardrail goes on in its next version
        assert saved.json()["data"]["version"] == 2, f"the save rewrote the version in review: {saved.text}"
    else:
        assert (saved.status_code, saved.json()["error"]["code"]) == (409, "review_open"), saved.text


async def test_a_resume_beside_a_publish_serves_the_version_that_went_live(
    unreviewed: tuple[AsyncClient, Any],
) -> None:
    """The publish of v2 is sent at each write and row lock of the resume in turn."""
    c, rt = unreviewed
    served: dict[int, tuple[int | None, int | None]] = {}
    for gap in range(1, MOST_GAPS):
        agent_id, ask, body = await draft_of(c, "agent")
        _data(await c.post(ask, json=body, headers=BUILDER_A), 201)
        pause = f"/v1/agents/{agent_id}/paused"
        _data(await c.post(pause, json={"paused": True}, headers=BUILDER_A))
        _data(await save_of(c, "agent", agent_id)())
        resume: Send = partial(c.post, pause, json={"paused": False}, headers=BUILDER_A)
        answers = await crossed(rt.db, gap, resume, partial(c.post, ask, json={"version": 2}, headers=BUILDER_A))
        if answers is None:
            break
        assert [a.status_code for a in answers] == [200, 201], [a.text for a in answers]
        served[gap] = await serving(c, agent_id)
    assert served and set(served.values()) == {(2, 2)}, f"by gap, the version named and the one served: {served}"


@pytest.mark.parametrize("change", ["turn-on", "turn-on in review", "seed"])
async def test_a_draft_saved_while_the_platform_changes_the_agent_is_kept(
    unreviewed: tuple[AsyncClient, Any], change: str
) -> None:
    """The person's save is sent just before the change takes the agent's row, after it read the published version."""
    c, rt = unreviewed
    rt.tool_directory = Directory()
    agent_id, ask, body = await draft_of(c, "agent")
    _data(await c.post(ask, json=body, headers=BUILDER_A), 201)
    with tenant_scope(TENANT):
        await TeamDefaults(rt.db).set_agent("team_a", agent_id, by="test")
    rt.settings = rt.settings.model_copy(update={"registry_auto_approve": change != "turn-on in review"})

    async def reworded(spec: Json) -> Json:
        return {**spec, "role": "Checks twice"}

    async def seeded() -> None:
        with tenant_scope(TENANT):
            await seed_agent_version(rt, agent_id, reworded, "Seed updated")

    answers = await crossed(
        rt.db, 1, seeded if change == "seed" else lambda: give(c, ADMIN_A), save_of(c, "agent", agent_id)
    )
    assert answers is not None
    saved = _data(answers[1])
    with tenant_scope(TENANT):
        row = await AgentRegistry(rt.db).row(agent_id)
        kept = await AgentRegistry(rt.db).version(agent_id, row.version)
    assert (row.version, kept.digest) == (2, saved["digest"]), f"the newest draft is {kept.saved_by}'s: {kept.note}"
    assert await serving(c, agent_id) == (1, 1)
    if change != "seed":
        given = _data(answers[0])
        assert (given["state"], given["skills"]) == ("waiting", []), given
