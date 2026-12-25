"""The data migration for tool access requests that already wait, by failure mode: a waiting run still names the asker
as its starter, so its apply step asks for a token for them in the deciding team and the decision is lost; a later
attempt of its event takes the asker from the stored event; a finished run or another event's run is rewritten; on SQL
Server, row security hides every row from the migration and it changes nothing."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from alembic.config import Config

from ops_service_kit.ids import new_id, now_iso
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema

from .test_drop_publish_policies import ROOT, _sql  # pyright: ignore[reportPrivateUsage]

BEFORE = "20261224_0300_eval_runs_delete"
ASKER = "james@harborpine.example"
ACCESS = "event:tools/tool_access.requested"
OTHER = "event:tools/risk_review.requested"
# What SQL Server's row security asks of a session, as a request's connection is set; PostgreSQL's owner needs none.
AS_TENANT = "EXEC sp_set_session_context @key = N'{}', @value = :v"
ENABLED = (
    "SELECT name, is_enabled FROM sys.security_policies "
    "WHERE name IN ('engine_runs_isolation', 'service_events_tenant')"
)


@pytest.fixture(params=DATABASES)
def url(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    if request.param != "mssql":
        yield request.getfixturevalue("emptied_database")
        return
    server, password = os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")
    with sql_server_schema("agents", server, password) as scratch:
        if scratch is None:
            pytest.skip(NO_SQL_SERVER)
        monkeypatch.setenv("OPS_DATABASE_URL", scratch)
        yield scratch


def test_a_waiting_access_request_no_longer_runs_as_the_asker(url: str) -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    command.downgrade(cfg, BEFORE)
    tenant, at = new_id("ten"), now_iso()
    waiting, finished, other = new_id("run"), new_id("run"), new_id("run")
    run = (
        "INSERT INTO engine_runs (id, tenant_id, team_id, workflow_id, version, digest, run_key, mode, status, "
        "created_by, started_via, started_by_approver, created_at, updated_at) VALUES (:id, :t, 'team_ops', "
        "'tool_access_request', 1, 'd', :id, 'live', :status, :by, :via, :no, :at, :at)"
    )
    event = (
        "INSERT INTO service_events (id, tenant_id, team_id, name, event_key, source, actor, payload, status, run_ids, "
        "attempts, recorded_at, updated_at) VALUES (:id, :t, 'team_ops', :name, :id, 'tools', :by, '{}', 'started', "
        "'[]', 1, :at, :at)"
    )
    session: list[tuple[str, dict[str, Any]]] = []
    if url.startswith("mssql"):
        session = [(AS_TENANT.format("tenant_id"), {"v": tenant}), (AS_TENANT.format("scope"), {"v": "tenant"})]
    row: dict[str, Any] = {"t": tenant, "by": ASKER, "at": at, "no": False}
    access_event, other_event = new_id("evt"), new_id("evt")
    asyncio.run(
        _sql(
            url,
            *session,
            (run, row | {"id": waiting, "status": "waiting", "via": ACCESS}),
            (run, row | {"id": finished, "status": "succeeded", "via": ACCESS}),
            (run, row | {"id": other, "status": "waiting", "via": OTHER}),
            (event, row | {"id": access_event, "name": "tool_access.requested"}),
            (event, row | {"id": other_event, "name": "risk_review.requested"}),
        )
    )
    command.upgrade(cfg, "head")
    *_, runs, events = asyncio.run(
        _sql(
            url,
            *session,
            ("SELECT id, created_by, started_via FROM engine_runs WHERE tenant_id = :t", {"t": tenant}),
            ("SELECT id, actor FROM service_events WHERE tenant_id = :t", {"t": tenant}),
        )
    )
    assert {r[0]: (r[1], r[2]) for r in runs} == {
        waiting: (ACCESS, None),
        finished: (ASKER, ACCESS),
        other: (ASKER, OTHER),
    }
    assert {r[0]: r[1] for r in events} == {access_event: None, other_event: ASKER}
    if url.startswith("mssql"):
        # The migration turns two policies off; both must be on again.
        (policies,) = asyncio.run(_sql(url, (ENABLED, {})))
        assert sorted(tuple(p) for p in policies) == [("engine_runs_isolation", True), ("service_events_tenant", True)]
