"""Bulk redrive, by failure mode: a bulk action touches a run outside its filter."""

from __future__ import annotations

import json
from typing import Any

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agents.store.engine import EngineTransactions
from ops_agents.store.tenancy import tenant_scope
from ops_engine.store import DefinitionStore
from ops_engine.store.tables import engine_definitions, engine_runs, engine_steps
from tests.api.test_action_roles import live_run, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.engine.test_lifecycle import definition
from tests.engine.test_lifecycle_rights import BUILDER, TENANT, unowned_live

Stack = tuple[AsyncClient, AsyncEngine]


async def ended(c: AsyncClient, engine: AsyncEngine, n: int, status: str, code: str, **values: Any) -> str:
    run_id = str((await c.post("/v1/runs", json=live_run(n), headers=BUILDER)).json()["data"]["runId"])
    failure = {"kind": "upstream" if code == "tool_failed" else "outage", "code": code}
    async with engine.begin() as conn:
        await conn.execute(
            engine_runs.update()
            .where(engine_runs.c.id == run_id)
            .values(status=status, error="it broke", failure=failure, **values)
        )
    return run_id


async def test_a_bulk_redrive_touches_only_the_runs_its_filter_matches(stack: Stack) -> None:  # noqa: F811
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    matched = await ended(c, engine, 1, "failed", "tool_failed")
    other_code = await ended(c, engine, 2, "failed", "unavailable")
    too_old = await ended(c, engine, 3, "stuck", "tool_failed", created_at="2001-01-01T00:00:00Z")
    filt = {"code": "tool_failed", "workflowId": "refunds", "createdFrom": "2020-01-01T00:00:00Z"}
    r = await c.post("/v1/runs/bulk", json={"action": "redrive", "filter": filt}, headers=BUILDER)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["changed"] == [matched], r.json()
    async with engine.connect() as conn:
        found = (await conn.execute(sa.select(engine_runs.c.id, engine_runs.c.status))).all()
    statuses = {row.id: row.status for row in found}
    assert (statuses[matched], statuses[other_code], statuses[too_old]) == ("queued", "failed", "stuck"), statuses


async def test_a_redrive_onto_live_is_refused_when_the_live_version_dropped_the_failed_step(
    stack: Stack,  # noqa: F811
) -> None:
    # Moving the run would leave it at a step the live version no longer has: refused, and the run stays failed.
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    gone = await ended(c, engine, 1, "failed", "tool_failed")
    kept = await ended(c, engine, 2, "failed", "tool_failed")
    async with engine.begin() as conn:
        for run_id, step in ((gone, "lookup"), (kept, "fields")):
            failure = {"kind": "upstream", "code": "tool_failed", "step": {"id": step}}
            await conn.execute(engine_runs.update().where(engine_runs.c.id == run_id).values(failure=failure))
    store = DefinitionStore(EngineTransactions(engine))
    with tenant_scope(TENANT):
        fixed = definition("refunds", outcome="refunded")
        version, _ = await store.publish("refunds", name="Fixed", definition=fixed, digest="f" * 64, now="n", by="seed")
        await store.go_live("refunds", version)
    refused = await c.post(f"/v1/runs/{gone}/redrive", json={"version": "live"}, headers=BUILDER)
    moved = await c.post(f"/v1/runs/{kept}/redrive", json={"version": "live"}, headers=BUILDER)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "step_not_in_version"), refused.text
    assert moved.status_code == 200, moved.text
    async with engine.connect() as conn:
        found = (await conn.execute(sa.select(engine_runs.c.id, engine_runs.c.status, engine_runs.c.version))).all()
    rows = {row.id: (row.status, row.version) for row in found}
    assert (rows[gone], rows[kept]) == (("failed", 1), ("queued", 2)), rows


async def test_a_stuck_run_waiting_at_a_removed_step_is_not_moved_onto_live(stack: Stack) -> None:  # noqa: F811
    # A stuck run records no failed step, only the node it waits at: the removed node still refuses the move.
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    waiting: dict[str, Any] = {"node": "lookup", "iteration": 0, "interruptId": "i1", "payload": {}}
    run_id = await ended(c, engine, 1, "stuck", "tool_failed", waiting=waiting)
    store = DefinitionStore(EngineTransactions(engine))
    with tenant_scope(TENANT):
        fixed = definition("refunds", outcome="refunded")
        version, _ = await store.publish("refunds", name="Fixed", definition=fixed, digest="f" * 64, now="n", by="seed")
        await store.go_live("refunds", version)
    refused = await c.post(f"/v1/runs/{run_id}/redrive", json={"version": "live"}, headers=BUILDER)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "step_not_in_version"), refused.text
    async with engine.connect() as conn:
        row = (
            await conn.execute(sa.select(engine_runs.c.status, engine_runs.c.version).where(engine_runs.c.id == run_id))
        ).one()
    assert (row.status, row.version) == ("stuck", 1), row


@pytest.mark.parametrize("renamed", [False, True], ids=["changed", "renamed"])
async def test_a_redrive_onto_live_is_refused_when_the_live_version_changed_a_decided_review(
    stack: Stack,  # noqa: F811
    renamed: bool,
) -> None:
    # A person approved what version 1 asked; on version 2 that approval would stand for another question.
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    run_id = await ended(c, engine, 1, "failed", "tool_failed")
    async with engine.begin() as conn:
        tenant = sa.select(engine_runs.c.tenant_id).where(engine_runs.c.id == run_id).scalar_subquery()
        row = {"run_id": run_id, "node_id": "review", "iteration": 1, "attempt": 1, "status": "ok", "port": "approve"}
        row |= {"effects": "human", "key": f"{run_id}:review:1:1", "started_at": "2026-12-01T00:00:00Z"}
        await conn.execute(engine_steps.insert().values(tenant_id=tenant, **row))
    fixed = definition("refunds")
    if renamed:
        fixed = json.loads(json.dumps(fixed).replace('"review"', '"second_look"'))
    for n in fixed["nodes"]:
        if n["id"] == "review":
            n["parameters"] = {"title": "Refund over 100, second look"}
    store = DefinitionStore(EngineTransactions(engine))
    with tenant_scope(TENANT):
        version, _ = await store.publish("refunds", name="Fixed", definition=fixed, digest="f" * 64, now="n", by="seed")
        await store.go_live("refunds", version)
    refused = await c.post(f"/v1/runs/{run_id}/redrive", json={"version": "live"}, headers=BUILDER)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "steps_changed"), refused.text
    async with engine.connect() as conn:
        found = sa.select(engine_runs.c.status, engine_runs.c.version).where(engine_runs.c.id == run_id)
        row_now = (await conn.execute(found)).one()
    assert (row_now.status, row_now.version) == ("failed", 1), row_now


async def test_a_redrive_onto_live_is_refused_while_the_workflow_has_no_live_version(stack: Stack) -> None:  # noqa: F811
    # Paused, the workflow serves no live version: moving the run onto it is refused and the run stays failed.
    c, engine = stack
    await unowned_live(engine, "refunds", by="seed")
    run_id = await ended(c, engine, 1, "failed", "tool_failed")
    async with engine.begin() as conn:
        t = engine_definitions
        await conn.execute(t.update().where(t.c.workflow_id == "refunds").values(stage="paused"))
    refused = await c.post(f"/v1/runs/{run_id}/redrive", json={"version": "live"}, headers=BUILDER)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "not_live"), refused.text
    async with engine.connect() as conn:
        status = (await conn.execute(sa.select(engine_runs.c.status).where(engine_runs.c.id == run_id))).scalar_one()
    assert status == "failed"
