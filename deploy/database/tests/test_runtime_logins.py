"""Each service that switches roles per transaction (SET LOCAL ROLE) works as its own deployed login: no superuser, no
BYPASSRLS, and a member of a role only once an install script or a migration made it one. On a scratch
database the files, documents and tools chains migrate; each login starts as staging's did, made by a roles.sql older
than the roles; then one path that grants membership runs alone: the chains' own migrations, or grants.sql as make
db-ddl writes it. After it, the login runs a team transaction as its tenant role and, where the service has one, the
outbox relay as its system role (tools has none).

Runs on the server of OPS_TEST_DATABASE_URL (make python-verify sets it); skipped without a PostgreSQL URL. Roles are
cluster-wide, so each case revokes the logins' memberships before it starts."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine

from ops_documents.store.document_types import document_types
from ops_documents.store.extractions import service_outbox as documents_outbox
from ops_documents.store.metadata import ROLE as DOCUMENTS_ROLE
from ops_documents.store.metadata import SYSTEM_ROLE as DOCUMENTS_SYSTEM
from ops_files.store import files as files_store
from ops_models.store.audit import outbox_relay as models_relay
from ops_models.store.tables import models_outbox
from ops_store import isolation
from ops_store.audit import AUDIT_EVENT
from ops_store.outbox import Relay, add
from ops_tools.store.connections import ROLE as TOOLS_ROLE
from ops_tools.store.connections import connection_tokens
from ops_tools.store.modules import service_outbox as tools_outbox
from ops_tools.store.tenancy import SYSTEM_ROLE as TOOLS_SYSTEM

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from postgres import Postgres
from schema import OFFLINE_URL, memberships, runtime_role

ROOT = Path(__file__).resolve().parents[3]
PASSWORD = "runtime-login-test"


@dataclass(frozen=True)
class Service:
    chain: str
    tenant_role: str
    # The relay's role and the outbox it reads; None for a service whose transactions only run as the tenant role.
    system_role: str | None
    outbox: sa.Table | None
    team_table: sa.Table
    # The revision a release goes back to and forward from: the one before the login's membership is granted.
    before: str
    # The revision that grants the membership.
    grants: str
    # For a chain that grants its roles in more than one step: the revision before the last grant, which a DBA's
    # offline upgrade starts from (an older range holds revisions that cannot render offline), and the roles that last
    # step grants. Empty: `before` and every role.
    last_step_from: str = ""
    step_grants: tuple[str, ...] = ()

    @property
    def roles(self) -> set[str]:
        return {self.tenant_role} | ({self.system_role} if self.system_role else set())

    @property
    def login(self) -> str:
        return runtime_role(self.chain)


SERVICES = [
    Service(
        "files",
        files_store.ROLE,
        files_store.SYSTEM_ROLE,
        files_store.service_outbox,
        files_store.files,
        "files_0011",
        "files_0012",
    ),
    Service(
        "documents",
        DOCUMENTS_ROLE,
        DOCUMENTS_SYSTEM,
        documents_outbox,
        document_types,
        "documents_0011",
        "documents_0012",
    ),
    Service(
        "tools",
        TOOLS_ROLE,
        TOOLS_SYSTEM,
        tools_outbox,
        connection_tokens,
        "tools_0043_conn_details_health",
        "tools_0081_store_roles",
        "tools_0080_police_tables",
        (TOOLS_SYSTEM,),
    ),
]


def _server() -> URL:
    raw = os.environ.get("OPS_TEST_DATABASE_URL", "")
    if not raw.startswith("postgresql"):
        pytest.skip("runtime logins run on PostgreSQL; set OPS_TEST_DATABASE_URL")
    return make_url(raw)


async def _admin(url: URL, *statements: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as c:
            for s in statements:
                await c.execute(sa.text(s))
    finally:
        await engine.dispose()


def _as_staging_made_it(scratch: URL) -> None:
    """Each login as a roles.sql older than files_0011 left it: a non-superuser login with its tables and no roles."""
    for s in SERVICES:
        statements = [
            f"DO $$ BEGIN CREATE ROLE {s.login} LOGIN; "
            f"EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$",
            f"ALTER ROLE {s.login} LOGIN PASSWORD '{PASSWORD}' NOSUPERUSER NOBYPASSRLS INHERIT",
            f"REVOKE {', '.join(sorted(s.roles))} FROM {s.login}",
        ]
        asyncio.run(_admin(scratch.set(database="postgres"), *statements))
        asyncio.run(
            _admin(
                scratch,
                f"GRANT USAGE ON SCHEMA public TO {s.login}",
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {s.login}",
                f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {s.login}",
            )
        )


def _migrate(scratch: URL, chain: str, target: str = "head", *, how: str = "upgrade") -> None:
    env = {**os.environ, "OPS_DATABASE_URL": scratch.render_as_string(hide_password=False)}
    done = subprocess.run(
        ["uv", "run", "alembic", how, target],
        check=False,
        cwd=ROOT / "services" / f"{chain}-service",
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, f"{chain} did not migrate: {done.stderr[-2000:]}"


@pytest.fixture(scope="module")
def scratch() -> Iterator[URL]:
    server = _server()
    url = server.set(database=f"{server.database}_logins")
    drop = f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'
    admin = server.set(database="postgres")
    asyncio.run(_admin(admin, drop))
    asyncio.run(_admin(admin, f'CREATE DATABASE "{url.database}"'))
    try:
        for s in SERVICES:
            _migrate(url, s.chain)
        yield url
    finally:
        asyncio.run(_admin(admin, drop))


async def _works_as_its_login(scratch: URL, s: Service) -> None:
    """A team transaction reads its team table as the tenant role and writes an event; the relay delivers it as the
    system role. Without an outbox, the team transaction alone."""
    engine = create_async_engine(scratch.set(username=s.login, password=PASSWORD))
    sent: list[dict[str, Any]] = []

    async def send(event: dict[str, Any]) -> None:
        sent.append(event)

    tenant = f"t_{uuid.uuid4().hex[:10]}"
    try:
        async with engine.connect() as c:
            flags = (
                await c.execute(sa.text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"))
            ).one()
        assert tuple(flags) == (False, False)
        with isolation.scope(tenant, "team_a"):
            async with isolation.isolated_tx(engine, role=s.tenant_role) as c:
                await c.execute(sa.select(sa.func.count()).select_from(s.team_table))
                if s.outbox is not None:
                    await add(
                        c, s.outbox, tenant_id=tenant, team_id="team_a", name="login.checked", key=tenant, payload={}
                    )
        if s.outbox is None:
            return
        assert await Relay(engine, s.outbox, send, role=s.system_role).once() >= 1
        assert tenant in {e["tenantId"] for e in sent}
    finally:
        await engine.dispose()


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.chain)
def test_the_chain_s_migrations_make_its_login_a_member(scratch: URL, service: Service) -> None:
    """Staging: a login made before the roles existed; the release command migrates as the superuser."""
    _as_staging_made_it(scratch)
    # Back to the revision that made the roles, then forward again as a release command would.
    _migrate(scratch, service.chain, service.before, how="downgrade")
    _migrate(scratch, service.chain, "head")
    asyncio.run(_works_as_its_login(scratch, service))


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.chain)
def test_grants_sql_makes_each_login_a_member_of_the_roles_its_tables_grant_to(scratch: URL, service: Service) -> None:
    """Every deploy applies grants.sql; it repairs a login whatever roles.sql it was made by."""
    _as_staging_made_it(scratch)
    pg = Postgres(_server().set(database="postgres").render_as_string(hide_password=False))
    url = scratch.render_as_string(hide_password=False)
    dump = pg.dump_schema(url)
    tables = {s.chain: [t.name for t in s.team_table.metadata.sorted_tables] for s in SERVICES}
    runtime = {s.chain: s.login for s in SERVICES}
    granted = pg.roles(url, {g for e in dump.entries for g in pg.grantees(e)})
    members = memberships(pg, dump.entries, runtime=runtime, tables=tables, sequences={}, roles=set(granted))
    assert members[service.login] == service.roles
    pg.execute(url, pg.grants_script(runtime, tables, {}, {}, members))
    asyncio.run(_works_as_its_login(scratch, service))


@pytest.mark.parametrize("service", SERVICES, ids=lambda s: s.chain)
def test_a_dba_upgrade_grants_the_membership_in_the_superuser_script(service: Service) -> None:
    """The DBA runs upgrade.sql as the migrator, who may not grant a role: the step's grants go to upgrade-roles.sql."""
    env = {**os.environ, "OPS_DATABASE_URL": OFFLINE_URL}
    done = subprocess.run(
        ["uv", "run", "alembic", "upgrade", f"{service.last_step_from or service.before}:{service.grants}", "--sql"],
        check=False,
        cwd=ROOT / "services" / f"{service.chain}-service",
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    body, moved = Postgres.superuser_statements(done.stdout)
    login = service.login
    # The step that also makes the role (tools) moves its CREATE ROLE there too; the memberships are what is checked.
    granted = (m.split(" THEN ")[1].split(";")[0] for m in moved)
    assert sorted(g for g in granted if g.startswith("GRANT ")) == sorted(
        f"GRANT {role} TO {login}" for role in (service.step_grants or service.roles)
    )
    assert f"TO {login}" not in body


class _Platform:
    """platform-service's audit intake as models-service's relay posts to it."""

    def __init__(self) -> None:
        self.tenants: list[str] = []

    async def post(self, path: str, body: Any, /, *, tenant: str, team: str) -> Any:
        self.tenants.append(tenant)
        return {"id": body["key"], "written": True}


def test_the_models_relay_drains_its_outbox_as_a_login_made_before_the_outbox(scratch: URL) -> None:
    """An install whose models login was made before models_outbox existed: roles.sql's table grants miss the outbox,
    so the relay must read, mark and prune it as a role a migration grants it to."""
    login = runtime_role("models")
    _migrate(scratch, "models", "20261128_0015_conn_per_account")
    asyncio.run(
        _admin(
            scratch.set(database="postgres"),
            f"DO $$ BEGIN CREATE ROLE {login} LOGIN; "
            f"EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$",
            f"ALTER ROLE {login} LOGIN PASSWORD '{PASSWORD}' NOSUPERUSER NOBYPASSRLS INHERIT",
        )
    )
    asyncio.run(
        _admin(
            scratch,
            f"GRANT USAGE ON SCHEMA public TO {login}",
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {login}",
        )
    )
    _migrate(scratch, "models")
    tenant = f"t_{uuid.uuid4().hex[:10]}"

    async def drain() -> list[str]:
        admin = create_async_engine(scratch)
        engine = create_async_engine(scratch.set(username=login, password=PASSWORD))
        platform = _Platform()
        try:
            async with admin.begin() as c:
                await add(c, models_outbox, tenant_id=tenant, team_id="t", name=AUDIT_EVENT, key=tenant, payload={})
            await models_relay(engine, platform).once()
            return platform.tenants
        finally:
            await engine.dispose()
            await admin.dispose()

    assert asyncio.run(drain()) == [tenant]
