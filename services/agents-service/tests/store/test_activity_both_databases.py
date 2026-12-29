"""The Activity list over records whose JSON column holds the word `null` or only text, through the store's own query
as the page calls it. By failure mode: a run's start row (`payload` is `null`) next to the decisions the list reads
out of the same column; the same rows under a status filter; a chat's events without data or with only text next to
the tool calls the list reads out of the same column; the activity of one case, which keeps the runs and chats linked
to it; an email and a form, which name their channel by the text after the source's prefix; a full page of
workflow tool calls with what each one sent; threads whose chat or hidden flag is missing, true or false. Each fails
when the database refuses the query, or reads a path out of such a value before it keeps the rows the list is about. On
PostgreSQL and SQL Server.

There are a few hundred rows of each kind, so that the database has a choice of plan; a pass holds for the plan it
chose."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_agents.store.activity import KINDS, Activity, Filters, Page, Scope
from ops_agents.store.cases import case_events, cases
from ops_agents.store.events import thread_events
from ops_agents.store.form_links import form_links
from ops_agents.store.graphs import graph_threads
from ops_agents.store.mailboxes import mailboxes
from ops_agents.store.tenancy import current_tenant, tenant_tx
from ops_agents.store.trigger_events import trigger_events
from ops_engine.store.tables import ENGINE_BUILD, engine_definitions, engine_runs, engine_steps, engine_work
from ops_service_kit.http import Json
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema

ROOT = Path(__file__).resolve().parents[2]
AT = "2026-11-16T09:00:00.000Z"
TEAM = "team_cards"
VERA = "vera@harborpine.example"
# Divisible by three: a third of the runs is in each status, and a third of the chats called a tool.
N = 300
THIRD = N // 3
LINKED = 30
# What the page asks for when no kind is chosen (api/routers/activity.py), and the scope of a person who may view every
# area of the team and their own chats.
SHOWN = tuple(k for k in KINDS if k != "background")
SCOPE = Scope(teams=dict.fromkeys(KINDS, (TEAM,)), owner=VERA)
# Narrower than the page's, which holds every kind: the run and decision rows read on their own.
WORKFLOWS = Scope(teams=dict.fromkeys(("workflow_run", "decision"), (TEAM,)), owner=VERA)


@pytest.fixture(scope="module", params=DATABASES)
def url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
        yield Settings().database_url
        return
    with sql_server_schema("agents", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as u:
        if u is None:
            pytest.skip(NO_SQL_SERVER)
        yield u


@pytest.fixture
async def engine(url: str) -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(url)
    yield e
    await e.dispose()


@pytest.fixture
def tenant() -> Iterator[str]:
    """A tenant of the test's own, with the team acting: the rows of another test are never counted."""
    name = f"t_{uuid4().hex[:10]}"
    with isolation.scope(name, TEAM):
        yield name


async def _holds(e: AsyncEngine, column: sa.Column[Any], text: str) -> int:
    """How many rows of the test's tenant hold exactly this JSON text in the column."""
    q = sa.select(sa.func.count()).where(
        column.table.c.tenant_id == current_tenant(), sa.cast(column, sa.String(60)) == text
    )
    async with tenant_tx(e) as c:
        return int((await c.execute(q)).scalar_one())


async def _runs_with_a_decision(e: AsyncEngine, tenant: str) -> list[str]:
    """N runs, each with the row that started it and the row a decided Human Task queued."""
    ids = [f"{tenant}_run_{i:03}" for i in range(N)]
    status = ("waiting", "succeeded", "failed")
    work = {
        "tenant_id": tenant,
        "team_id": TEAM,
        "status": "done",
        "build": ENGINE_BUILD,
        "available_at": 0.0,
        "created_at": AT,
    }
    decided = {
        "resume": {"decision": "approved", "reason": None, "by": VERA},
        "payload": None,
        "at": AT,
        "interruptId": "review",
    }
    async with tenant_tx(e) as c:
        await c.execute(
            engine_definitions.insert().values(
                tenant_id=tenant,
                workflow_id="card_dispute",
                version=1,
                digest="d1",
                name="Card dispute",
                definition={},
                created_at=AT,
                created_by=VERA,
                team_id=TEAM,
                stage="live",
                description="",
                trigger="manual",
                startable=True,
                takes_files=False,
            )
        )
        await c.execute(
            engine_runs.insert(),
            [
                {
                    "id": run_id,
                    "tenant_id": tenant,
                    "team_id": TEAM,
                    "workflow_id": "card_dispute",
                    "version": 1,
                    "digest": "d1",
                    "run_key": run_id,
                    "mode": "live",
                    "status": status[i % 3],
                    "created_by": VERA,
                    "created_at": AT,
                    "updated_at": AT,
                }
                for i, run_id in enumerate(ids)
            ],
        )
        # As ops_engine writes a run's start row: no payload, which the JSON column stores as the word null.
        await c.execute(
            engine_work.insert(),
            [
                row
                for run_id in ids
                for row in (
                    {**work, "run_id": run_id, "kind": "start", "payload": None, "dedupe_key": f"start:{run_id}"},
                    {**work, "run_id": run_id, "kind": "resume", "payload": decided, "dedupe_key": f"resume:{run_id}"},
                )
            ],
        )
    assert await _holds(e, engine_work.c.payload, "null") == N
    return ids


async def _chats_with_events(e: AsyncEngine, tenant: str) -> list[str]:
    """N chats, each with an event without data and one that is only text; every third also called a tool."""
    ids = [f"{tenant}_chat_{i:03}" for i in range(N)]
    meta = {"chat": True, "ownerEmail": VERA, "agentId": "cards", "agentName": "Cards", "title": "A late refund"}
    called: dict[str, Any] = {"tool": "crm.lookup", "status": "ok", "input": {}}
    events: list[dict[str, Any]] = []
    for i, thread_id in enumerate(ids):
        held: list[tuple[str, Any]] = [("node", None), ("text", "Your refund is on its way.")]
        held += [("tool_end", called)] if i % 3 == 0 else []
        for seq, (kind, data) in enumerate(held, 1):
            events.append(
                {
                    "id": f"{tenant}_{i:03}_{seq}",
                    "thread_id": thread_id,
                    "seq": seq,
                    "type": kind,
                    "at": AT,
                    "data": data,
                    "team_id": TEAM,
                }
            )
    async with tenant_tx(e) as c:
        await c.execute(
            graph_threads.insert(),
            [
                {
                    "id": thread_id,
                    "graph": "agent_wrapper",
                    "meta": meta,
                    "team_id": TEAM,
                    "owner": VERA,
                    "created_at": AT,
                    "updated_at": AT,
                    "status": "idle" if i % 3 else "error",
                }
                for i, thread_id in enumerate(ids)
            ],
        )
        await c.execute(thread_events.insert(), events)
    assert await _holds(e, thread_events.c.data, "null") == N
    assert await _holds(e, thread_events.c.data, '"Your refund is on its way."') == N
    return ids


async def _page(
    e: AsyncEngine,
    kinds: tuple[str, ...] = SHOWN,
    statuses: tuple[str, ...] = (),
    case: tuple[str, str] | None = None,
    scope: Scope = SCOPE,
) -> Page:
    filters = Filters(kinds=kinds, statuses=statuses, case=case)
    found = await Activity(e).page(scope, filters, page=1, page_size=100)
    assert len(found.rows) == min(found.total, 100)
    return found


async def test_the_list_holds_every_run_and_decision_with_and_without_a_kind(engine: AsyncEngine, tenant: str) -> None:
    await _runs_with_a_decision(engine, tenant)
    found = await _page(engine)
    assert (found.total, found.by_kind) == (2 * N, {"workflow_run": N, "decision": N})
    assert {r.outcome for r in found.rows if r.kind == "decision"} == {"approved"}
    assert {k: (await _page(engine, kinds=(k,))).total for k in KINDS} == {
        k: N if k in ("workflow_run", "decision") else 0 for k in KINDS
    }


async def test_a_status_keeps_its_own_runs_and_decisions(engine: AsyncEngine, tenant: str) -> None:
    await _runs_with_a_decision(engine, tenant)
    for scope in (WORKFLOWS, SCOPE):
        done = await _page(engine, statuses=("done",), scope=scope)
        assert (done.total, done.by_kind) == (THIRD + N, {"workflow_run": THIRD, "decision": N})
    waiting = await _page(engine, statuses=("waiting",))
    assert (waiting.total, waiting.by_kind) == (THIRD, {"workflow_run": THIRD})


async def test_chats_whose_events_hold_no_data_or_only_text_are_listed(engine: AsyncEngine, tenant: str) -> None:
    await _chats_with_events(engine, tenant)
    found = await _page(engine)
    assert (found.total, found.by_kind) == (N + THIRD, {"chat": N, "tool_call": THIRD})
    assert (await _page(engine, kinds=("tool_call",))).rows[0].title == "crm.lookup"
    failed = await _page(engine, statuses=("failed",))
    assert (failed.total, failed.by_kind) == (THIRD, {"chat": THIRD})


async def test_a_case_lists_its_linked_runs_and_chats(engine: AsyncEngine, tenant: str) -> None:
    runs = await _runs_with_a_decision(engine, tenant)
    chats = await _chats_with_events(engine, tenant)
    case_id = f"{tenant}_case"
    refs = [("run", r) for r in runs[:LINKED]] + [("chat", t) for t in chats[:LINKED]]
    async with tenant_tx(engine) as c:
        await c.execute(
            cases.insert().values(
                id=case_id,
                team_id=TEAM,
                subject="A late refund",
                status="open",
                priority="normal",
                response_due_at=AT,
                resolution_due_at=AT,
                created_by=VERA,
                created_at=AT,
                updated_at=AT,
            )
        )
        await c.execute(
            case_events.insert(),
            [
                {
                    "id": f"{case_id}_{i}",
                    "case_id": case_id,
                    "kind": kind,
                    "ref": ref,
                    "detail": "",
                    "by": VERA,
                    "at": AT,
                }
                for i, (kind, ref) in enumerate(refs)
            ],
        )
    found = await _page(engine, case=(case_id, TEAM))
    assert found.by_kind == {
        "case": 2 * LINKED,
        "workflow_run": LINKED,
        "decision": LINKED,
        "chat": LINKED,
        "tool_call": LINKED // 3,
    }
    done = await _page(engine, case=(case_id, TEAM), statuses=("done",))
    assert done.by_kind == {
        "case": 2 * LINKED,
        "workflow_run": LINKED // 3,
        "decision": LINKED,
        "chat": LINKED - LINKED // 3,
        "tool_call": LINKED // 3,
    }


async def test_an_email_and_a_form_name_their_channel(engine: AsyncEngine, tenant: str) -> None:
    address, form_id = "disputes@harborpine.example", f"{tenant}_form"
    made = {"team_id": TEAM, "created_by": VERA, "created_at": AT}
    received = {
        "team_id": TEAM,
        "workflow_id": "card_dispute",
        "sender": VERA,
        "subject": "A late refund",
        "received_at": AT,
        "outcome": "started",
        "detail": "{}",
        "recorded_at": AT,
    }
    async with tenant_tx(engine) as c:
        await c.execute(
            mailboxes.insert().values(
                id=f"{tenant}_box", name="Disputes", address=address, provider="imap", updated_at=AT, **made
            )
        )
        await c.execute(
            form_links.insert().values(
                id=form_id,
                workflow_id="card_dispute",
                slug=form_id,
                mode="public",
                title="Dispute a charge",
                token_hash=form_id,
                expires_at=AT,
                daily_cap=10,
                **made,
            )
        )
        await c.execute(
            trigger_events.insert(),
            [
                {**received, "id": f"{tenant}_{n}", "event_key": f"{tenant}_{n}", "source": source}
                for n, source in enumerate((f"email:{address}", f"form:{form_id}"))
            ],
        )
    found = await _page(engine)
    assert {(r.kind, r.source_id, r.source_name) for r in found.rows} == {
        ("email", f"{tenant}_box", "Disputes"),
        ("form", form_id, "Dispute a charge"),
    }


async def test_a_full_page_of_workflow_tool_calls_says_what_each_sent(engine: AsyncEngine, tenant: str) -> None:
    run_id = (await _runs_with_a_decision(engine, tenant))[0]
    async with tenant_tx(engine) as c:
        await c.execute(
            engine_steps.insert(),
            [
                {
                    "tenant_id": tenant,
                    "run_id": run_id,
                    "node_id": f"send_{i // 2}",
                    "iteration": 0,
                    "attempt": i % 2 + 1,
                    "status": "ok",
                    "effects": "write",
                    "key": f"{run_id}:{i}",
                    "input": {"operation": "crm.note", "input": {"n": i}},
                    "started_at": AT,
                    "node_type": "ops.action.tool",
                }
                for i in range(100)
            ],
        )
    found = await _page(engine, kinds=("tool_call",))
    called = await Activity(engine).calls([r.model_dump() for r in found.rows])
    assert called == {
        f"{run_id}:send_{i // 2}:0:{i % 2 + 1}": {"tool": "crm.note", "input": {"n": i}} for i in range(100)
    }


async def test_a_flag_that_is_false_reads_as_one_that_is_missing(engine: AsyncEngine, tenant: str) -> None:
    flags: dict[str, Json] = {
        "run": {},
        "run_not_a_chat": {"chat": False},
        "chat": {"chat": True},
        "chat_not_hidden": {"chat": True, "hidden": False},
        "chat_hidden": {"chat": True, "hidden": True},
    }
    async with tenant_tx(engine) as c:
        await c.execute(
            graph_threads.insert(),
            [
                {
                    "id": f"{tenant}_{name}",
                    "graph": "agent_wrapper",
                    "meta": {"ownerEmail": VERA, **meta},
                    "team_id": TEAM,
                    "owner": VERA,
                    "created_at": AT,
                    "updated_at": AT,
                    "status": "idle",
                }
                for name, meta in flags.items()
            ],
        )
        await c.execute(
            thread_events.insert(),
            [
                {
                    "id": f"{tenant}_{name}_called",
                    "thread_id": f"{tenant}_{name}",
                    "seq": 1,
                    "type": "tool_end",
                    "at": AT,
                    "data": {"tool": "crm.lookup", "status": "ok", "input": {}},
                    "team_id": TEAM,
                }
                for name in ("run", "run_not_a_chat")
            ],
        )
    found = await _page(engine)
    assert {(r.kind, (r.ref_id or "").removeprefix(f"{tenant}_")) for r in found.rows} == {
        ("agent_run", "run"),
        ("agent_run", "run_not_a_chat"),
        ("chat", "chat"),
        ("chat", "chat_not_hidden"),
        ("tool_call", "run"),
        ("tool_call", "run_not_a_chat"),
    }
