"""The data migration for tool access requests whose decision can still be applied, by failure mode: a waiting run
names the asker as its starter, so its apply step asks for a token for them in the deciding team; a run that already
failed that way keeps the asker through a retry; another finished run, another failure or another event's run is
rewritten; the migrator only owns the table on PostgreSQL, or is filtered by row security on SQL Server, so the
upgrade stops or changes nothing."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from ops_service_kit.ids import new_id, now_iso
from ops_store.testing import DATABASES, NO_SQL_SERVER, sql_server_schema

from .test_drop_publish_policies import ROOT, _sql  # pyright: ignore[reportPrivateUsage]

BEFORE = "20261224_0300_eval_runs_delete"
REVISION = "20261225_0100_access_starter"
ASKER = "james@harborpine.example"
ACCESS = "event:tools/tool_access.requested"
OTHER = "event:tools/risk_review.requested"
AS_TENANT = "EXEC sp_set_session_context @key = N'{}', @value = :v"
ENABLED = "SELECT is_enabled FROM sys.security_policies WHERE name = 'engine_runs_isolation'"
FORCED = "SELECT relforcerowsecurity FROM pg_class WHERE relname = 'engine_runs'"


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


def _upgrade_as_a_deployment_does(url: str, cfg: Config) -> None:
    """On PostgreSQL the upgrade runs as a login that owns the table, is no superuser and has no BYPASSRLS, as a
    deployment's migrator does."""
    if url.startswith("mssql"):
        command.upgrade(cfg, REVISION)
        return
    admin = sa.engine.make_url(url)
    role = f"ops_migrator_{new_id('r')[2:10].lower()}"
    asyncio.run(
        _sql(
            url,
            (f"CREATE ROLE {role} LOGIN PASSWORD 'pw' NOBYPASSRLS NOSUPERUSER", {}),
            (f"GRANT USAGE, CREATE ON SCHEMA public TO {role}", {}),
            (f"GRANT SELECT, UPDATE ON alembic_version TO {role}", {}),
            (f"ALTER TABLE engine_runs OWNER TO {role}", {}),
        )
    )
    try:
        with pytest.MonkeyPatch.context() as env:
            env.setenv(
                "OPS_DATABASE_URL", admin.set(username=role, password="pw").render_as_string(hide_password=False)
            )
            command.upgrade(cfg, REVISION)
    finally:
        asyncio.run(
            _sql(
                url,
                (f"ALTER TABLE engine_runs OWNER TO {admin.username}", {}),
                (f"REVOKE ALL ON alembic_version FROM {role}", {}),
                (f"REVOKE ALL ON SCHEMA public FROM {role}", {}),
                (f"DROP ROLE {role}", {}),
            )
        )


def test_an_access_run_whose_decision_can_still_apply_no_longer_runs_as_the_asker(url: str) -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    command.downgrade(cfg, BEFORE)
    tenant, at = new_id("ten"), now_iso()
    waiting, lost, finished, broken, other = (new_id("run") for _ in range(5))
    run = (
        "INSERT INTO engine_runs (id, tenant_id, team_id, workflow_id, version, digest, run_key, mode, status, "
        "outcome, created_by, started_via, started_by_approver, created_at, updated_at) VALUES (:id, :t, 'team_ops', "
        "'tool_access_request', 1, 'd', :id, 'live', :status, :outcome, :by, :via, :no, :at, :at)"
    )
    session: list[tuple[str, dict[str, Any]]] = []
    if url.startswith("mssql"):
        session = [(AS_TENANT.format("tenant_id"), {"v": tenant}), (AS_TENANT.format("scope"), {"v": "tenant"})]
    row: dict[str, Any] = {"t": tenant, "by": ASKER, "at": at, "no": False, "via": ACCESS, "outcome": None}
    asyncio.run(
        _sql(
            url,
            *session,
            (run, row | {"id": waiting, "status": "waiting"}),
            (run, row | {"id": lost, "status": "failed", "outcome": "not_applied"}),
            (run, row | {"id": finished, "status": "succeeded", "outcome": "granted"}),
            (run, row | {"id": broken, "status": "failed"}),
            (run, row | {"id": other, "status": "waiting", "via": OTHER}),
        )
    )
    _upgrade_as_a_deployment_does(url, cfg)
    *_, runs = asyncio.run(
        _sql(url, *session, ("SELECT id, created_by, started_via FROM engine_runs WHERE tenant_id = :t", {"t": tenant}))
    )
    assert {r[0]: (r[1], r[2]) for r in runs} == {
        waiting: (ACCESS, None),
        lost: (ACCESS, None),
        finished: (ASKER, ACCESS),
        broken: (ASKER, ACCESS),
        other: (ASKER, OTHER),
    }
    # The table's row security is back as it was.
    (kept,) = asyncio.run(_sql(url, (ENABLED if url.startswith("mssql") else FORCED, {})))
    assert [tuple(r) for r in kept] == [(True,)]
