"""kb-service in-process on the compose PostgreSQL (`make db-up`), migrated by its own chain, and on a scratch SQL
Server database holding the chain's golden DDL when OPS_MSSQL_SERVER and MSSQL_SA_PASSWORD are set
(ops_store.testing). The test files in BOTH_DATABASES run on both; the rest have not been run on SQL Server yet and
run on PostgreSQL alone."""

from __future__ import annotations

import asyncio
import os
import re
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractAsyncContextManager, suppress
from pathlib import Path
from tempfile import mkdtemp
from typing import Any, Self
from uuid import uuid4
from weakref import WeakKeyDictionary

import httpx
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from ops_identity import Auth, CurrentPrincipal
from ops_kb import app as kb_app
from ops_kb import jobs as kb_jobs
from ops_kb import source_settings
from ops_kb.agents import AgentDirectory, StaticAgents
from ops_kb.ai import AiClients
from ops_kb.app import create_kb_app, who
from ops_kb.embedding import Embedder
from ops_kb.files import FileIntake, KnowledgeFiles
from ops_kb.people import PeopleDirectory
from ops_kb.query_steps import QueryModel
from ops_kb.reading_jobs import READING_JOB
from ops_kb.readings import Readings
from ops_kb.schedule import queue_readings
from ops_kb.service import KnowledgeService, Who
from ops_kb.store import knowledge
from ops_service_kit.contract import response_checker
from ops_service_kit.settings import Settings
from ops_service_kit.testdb import isolate_from_stack, refusal, unanswered_endpoints, use_worker_database
from ops_store import background, hang_watch, isolation
from ops_store.jobs import CLAIMED, QUEUED
from ops_store.retry import try_again
from ops_store.testing import DATABASES, NO_SQL_SERVER, postgresql_only, sql_server_schema

from .readings_fake import LocalReadings

ROOT = Path(__file__).parents[1]
# The test files that run on SQL Server too; the store-mssql job in .github/workflows/ci.yml runs the same list.
BOTH_DATABASES = frozenset(
    {
        "test_word_search.py",
        "test_meaning_search.py",
        "test_embed_claims.py",
        "test_kb_isolation.py",
        "test_kb_changed.py",
        "test_team_isolation.py",
        "test_background_tenants.py",
        "test_system_user_predicates.py",
        "test_lookup_indexes.py",
        "test_list_routes.py",
        "test_statement_budget.py",
        "test_table_rows_default.py",
        "test_source_settings.py",
        "test_failed_document_shown_everywhere.py",
        "test_added_file_names.py",
        "test_add_existing_files.py",
        "test_durable_jobs.py",
        "test_reading_jobs.py",
        "test_doc_trust.py",
        "test_retire_and_clean_up.py",
        "test_unused_documents.py",
        "test_fix_list.py",
        "test_fix_list_expiry.py",
        "test_changed_document_keeps_answering.py",
        "test_copy_on_a_base_page.py",
        "test_what_answers.py",
        "test_cleaning.py",
        "test_rebuild.py",
        "test_repeats_lease.py",
        "test_unusable_reading.py",
        "test_runs_say_what_ran.py",
        "test_scope_rules.py",
        "test_search_access_rules.py",
        "test_unit_words.py",
        "test_write_order.py",
        "test_search_filters.py",
        "test_documents_table.py",
        "test_embedder_across_accounts.py",
    }
)


# The run's own stderr, which no capture hides.
RUN_STDERR = pytest.StashKey[int]()


def pytest_configure(config: pytest.Config) -> None:
    config.stash[RUN_STDERR] = os.dup(2)
    use_worker_database()
    hang_watch.register(config)
    isolate_from_stack()
    # The app asks agents-service who uses a knowledge base and sends it events; a test that needs an answer passes
    # its own `agents` or `events_to`, and the rest get an address nothing answers on.
    unanswered_endpoints("agents")
    # Before any fixture or migration: the test database only, never the live one (ops_service_kit.testdb).
    if (why := refusal(Settings().database_url, os.environ.get("OPS_TEST_DATABASE_URL"))) is not None:
        pytest.exit(why, returncode=4)
    config.addinivalue_line("markers", "postgresql_only(why): runs on PostgreSQL only, for the reason given")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if item.path.name not in BOTH_DATABASES and item.get_closest_marker("postgresql_only") is None:
            item.add_marker(pytest.mark.postgresql_only("not in BOTH_DATABASES"))
    keep, dropped = postgresql_only(items)
    if dropped:
        config.hook.pytest_deselected(items=[i for i in items if i not in keep])
        items[:] = keep
        terminal = config.pluginmanager.get_plugin("terminalreporter")
        for nodeid, why in dropped:
            if terminal is not None and why != "not in BOTH_DATABASES":
                terminal.write_line(f"postgresql only: {nodeid}: {why}")


@pytest.fixture(autouse=True)
def query_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    """The query alias the tests and their pins assert on, whatever a developer's stack exports for its own: make
    passes a worktree's .env into tests."""
    monkeypatch.setenv("OPS_KB_QUERY_ALIAS", "bank-standard")


@pytest.fixture(scope="session", params=DATABASES)
def database_url(request: pytest.FixtureRequest) -> Iterator[str]:
    if request.param == "postgresql":
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
        yield Settings().database_url
        return
    with sql_server_schema("kb", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as url:
        if url is None:
            pytest.skip(NO_SQL_SERVER)
        yield url


TENANT_TABLES = [t for t in knowledge.metadata.sorted_tables if "tenant_id" in t.c]
# The tables a loop finds another tenant's work through, which are the ones SQL Server's system user reads.
FOUND_THROUGH = (knowledge.kb_sources, knowledge.kb_jobs, knowledge.kb_outbox)
CLEAN_UP = "test: the suite deletes the tenants an ended test made"
# The longest a test waits for the sessions of SQL Server to be read.
LOCKS_READ_S = 10


async def _tenants(engine: AsyncEngine) -> set[str]:
    """Every tenant with a row in the database; on SQL Server, every tenant a loop would find."""
    mssql = engine.dialect.name == "mssql"
    tables = FOUND_THROUGH if mssql else TENANT_TABLES
    async with isolation.system_tx(engine, CLEAN_UP, role=knowledge.SYSTEM_ROLE if mssql else None) as c:
        return set((await c.execute(sa.union(*[sa.select(t.c.tenant_id) for t in tables]))).scalars())


_SESSIONS = sa.text(
    "SELECT s.session_id AS pid, s.status AS state, s.open_transaction_count AS open_tx,"
    " coalesce(r.wait_type, 'nothing') AS wait, coalesce(r.blocking_session_id, 0) AS blocked_by,"
    " datediff_big(second, coalesce(r.start_time, s.last_request_end_time, s.login_time), getdate()) AS seconds,"
    " t.text AS said"
    " FROM sys.dm_exec_sessions s"
    " LEFT JOIN sys.dm_exec_requests r ON r.session_id = s.session_id"
    " LEFT JOIN sys.dm_exec_connections c ON c.session_id = s.session_id"
    " OUTER APPLY sys.dm_exec_sql_text(coalesce(r.sql_handle, c.most_recent_sql_handle)) t"
    " WHERE s.database_id = db_id() AND s.session_id <> @@SPID ORDER BY s.session_id"
)
# What a session waits for, and what it keeps others from writing. A lock on a table carries the table's number, one
# on a row or a page the number of its index.
_LOCKS = sa.text(
    "SELECT DISTINCT l.request_session_id AS pid, l.request_status AS status, l.resource_type AS kind,"
    " l.request_mode AS mode, coalesce(o.name, '') AS on_table"
    " FROM sys.dm_tran_locks l"
    " LEFT JOIN sys.partitions p ON p.hobt_id = l.resource_associated_entity_id AND l.resource_type <> 'OBJECT'"
    " LEFT JOIN sys.objects o ON o.object_id ="
    " CASE WHEN l.resource_type = 'OBJECT' THEN l.resource_associated_entity_id ELSE p.object_id END"
    " WHERE l.resource_database_id = db_id() AND l.resource_type <> 'DATABASE'"
    " AND (l.request_status <> 'GRANT' OR l.request_mode NOT IN ('IS', 'S', 'Sch-S'))"
)
_VERB = re.compile(
    r"\b(UPDATE|INSERT INTO|DELETE FROM|MERGE INTO|EXECUTE|EXEC)\s+([\w.@\[\]]+)"
    r"|\b(SELECT)\b.*?\bFROM\s+([\w.\[\]]+)|\b(COMMIT|ROLLBACK|REVERT|SET)\b",
    re.IGNORECASE | re.DOTALL,
)


def _verb_and_table(statement: str | None) -> str:
    """Never the statement's text, which may hold a value."""
    found = _VERB.search(statement or "")
    return " ".join(part for part in found.groups() if part) if found else "not known"


def _lock_lines(url: str) -> list[str]:
    """Each session on the suite's SQL Server database, what it waits for and what it holds."""
    reader = sa.create_engine(
        sa.make_url(url).set(drivername="mssql+pyodbc"), poolclass=NullPool, isolation_level="AUTOCOMMIT"
    )
    with reader.connect() as c:
        c.execute(sa.text("SET LOCK_TIMEOUT 1000"))
        sessions = c.execute(_SESSIONS).mappings().all()
        held: dict[tuple[int, bool], list[str]] = {}
        for k in c.execute(_LOCKS).mappings():
            lock = f"{k['kind']} {k['mode']}" + (f" on {k['on_table']}" if k["on_table"] else "")
            held.setdefault((k["pid"], k["status"] == "GRANT"), []).append(lock)
    return [
        f"pid {s['pid']} | {s['state']}, {s['open_tx']} open transaction(s) | waits on {s['wait']} | "
        f"for {s['seconds']} s | blocked by {s['blocked_by'] or 'nobody'} | "
        f"lock {', '.join(sorted(held.get((s['pid'], False), []))) or 'none'} | "
        f"holds {', '.join(sorted(held.get((s['pid'], True), []))) or 'none'} | "
        f"last statement {_verb_and_table(s['said'])}"
        for s in sessions
    ]


def _say_who_holds_the_lock(url: str, asked: str, stderr: int) -> None:
    """Prints them on the run's own stderr. Read on a thread of its own, since a driver call cannot be given up; the
    event loop waits for it, so the holder is still there to be read."""
    lines = [f"database: the database asked to try again: {asked}"]

    def read() -> None:
        try:
            lines.extend(_lock_lines(url))
        except Exception as e:
            lines.append(f"database: its holder could not be read: {type(e).__name__}")

    reading = threading.Thread(target=read, daemon=True)
    reading.start()
    reading.join(LOCKS_READ_S)
    if len(lines) == 1:
        lines.append(f"database: its holder could not be read within {LOCKS_READ_S} s")
    os.write(stderr, ("\n" + "\n".join(lines) + "\n").encode())


def _limit_lock_waits(engine: AsyncEngine, url: str, stderr: int) -> None:
    """The product's limit on a lock wait (ops_store.database.open_database) on SQL Server, where a wait has none of
    its own: a test that meets a held lock then fails on its statement instead of standing still."""

    def limit(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(f"SET LOCK_TIMEOUT {round(Settings().db.lock_wait_s * 1000)}")
        cursor.close()

    def refused(context: ExceptionContext) -> None:
        if not try_again(context.sqlalchemy_exception):
            return
        # As in the product: the driver may report this under the state of a lost connection.
        context.is_disconnect = False
        # The test fails on its own error, whatever happens to the print.
        with suppress(Exception):
            number = re.search(r"\((\d+)\) \(SQL", str(context.original_exception))
            error = f"error {number[1] if number else 'not known'}"
            _say_who_holds_the_lock(url, f"{error} on {_verb_and_table(context.statement)}", stderr)

    event.listen(engine.sync_engine, "connect", limit)
    event.listen(engine.sync_engine, "handle_error", refused)


@pytest.fixture
async def engine(database_url: str, request: pytest.FixtureRequest) -> AsyncIterator[AsyncEngine]:
    """An engine on the suite's database. The tenants a test made are deleted when it ends: the schedule, the job
    worker, the relay and embedding serve every tenant, so rows left behind are work a later test's loop does first.
    Each is deleted in its own scope, since SQL Server's row filter hides the rows from any other."""
    engine = create_async_engine(database_url)
    if engine.dialect.name == "mssql":
        _limit_lock_waits(engine, database_url, request.config.stash[RUN_STDERR])
    before = await _tenants(engine)
    yield engine
    for made in await _tenants(engine) - before:
        with isolation.tenant_wide(CLEAN_UP, tenant_id=made):
            async with isolation.isolated_tx(engine) as c:
                for table in reversed(TENANT_TABLES):
                    await c.execute(table.delete().where(table.c.tenant_id == made))
    await engine.dispose()


async def written(engine: AsyncEngine, tenant: str, reason: str, *updates: sa.Update) -> None:
    """Runs updates the API cannot make, in the tenant's scope as the store's own writes run, and checks that each one
    matched a row. SQL Server's row filter hides every row from a connection that carries no session context, so an
    update on `engine.begin()` there matches nothing and raises nothing, so a test starts from the wrong state."""
    with isolation.tenant_wide(reason, tenant_id=tenant):
        async with isolation.isolated_tx(engine) as c:
            for update in updates:
                done = await c.execute(update)
                assert done.rowcount > 0, f"{reason}: no row matched"


# Each client's file store, so a test can put bytes in it the way the console uploads to Files before adding the id.
intakes: WeakKeyDictionary[httpx.AsyncClient, FileIntake] = WeakKeyDictionary()


async def _idle(*_: object, **__: object) -> None:
    return


class Serving(httpx.AsyncClient):
    """A client whose app runs its real job worker while the client is open. The app's periodic loops stay off, since
    each test drives those itself."""

    def __init__(self, app: FastAPI, **kwargs: Any) -> None:
        super().__init__(transport=httpx.ASGITransport(app=app), **kwargs)
        self.app = app
        self.lifespans: list[AbstractAsyncContextManager[Any]] = []

    async def __aenter__(self) -> Self:
        with pytest.MonkeyPatch.context() as patched:
            for loop in ("keep_syncing", "run_relay", "keep_embedding"):
                patched.setattr(kb_app, loop, _idle)
            lifespan = self.app.router.lifespan_context(self.app)
            await lifespan.__aenter__()
        self.lifespans.append(lifespan)
        return await super().__aenter__()

    async def __aexit__(self, *exc: Any) -> None:
        await super().__aexit__(*exc)
        await self.lifespans.pop().__aexit__(*exc)


async def readings_indexed(engine: AsyncEngine, tenant: str) -> None:
    """Waits until none of the tenant's reading jobs is queued or running."""
    j = knowledge.kb_jobs.c
    left = sa.select(sa.func.count()).where(
        j.tenant_id == tenant, j.kind == READING_JOB, j.status.in_((QUEUED, CLAIMED))
    )
    for _ in range(2000):
        with isolation.tenant_wide("test: the reading jobs still open", tenant_id=tenant):
            async with isolation.isolated_tx(engine) as c:
                if not (await c.execute(left)).scalar_one():
                    return
        await asyncio.sleep(0.02)
    raise AssertionError("a reading job never ended")


async def read_waiting(service: KnowledgeService) -> int:
    """The knowledge schedule's look at the files documents wait on, with the jobs it queued run to their end, as a
    server runs them; how many it queued."""
    engine = service.store.engine
    runner = kb_jobs.readers(service, beats=knowledge.heartbeats(engine))
    async with background.supervisor():
        queued = await queue_readings(service)
        await runner.pump()
        await runner.drain()
        for tenant in await service.store.tenants():
            await readings_indexed(engine, tenant)
    return queued


async def sync_run(client: httpx.AsyncClient, source_id: str, **request: Any) -> dict[str, Any]:
    """Sync now on a sync that ends within the request's wait: answered 200 with the ended run and its counts."""
    asked = await client.post(f"/v1/sources/{source_id}/sync", **request)
    assert asked.status_code == 200, asked.text
    run = asked.json()["data"]
    assert run["status"] not in ("queued", "running"), run
    return run


async def run_end(client: httpx.AsyncClient, run: dict[str, Any], headers: Any = None) -> dict[str, Any]:
    """The run once it is neither queued nor running."""
    for _ in range(1500):
        run = (await client.get(f"/v1/sync-runs/{run['id']}", headers=headers)).json()["data"]
        if run["status"] not in ("queued", "running"):
            return run
        await asyncio.sleep(0.02)
    raise AssertionError(f"the sync never ended: {run}")


@pytest.fixture
def sections_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    """A new source cuts at every heading. For tests whose documents are a few short sections, each found by itself:
    joined, as a new source has them, each document would be one chunk."""

    def apart(kind: str, **known: Any) -> source_settings.SourceSettings:
        start = source_settings.offered(kind, **known)
        return start.model_copy(update={"ingest": start.ingest.model_copy(update={"join_sections": False})})

    monkeypatch.setattr("ops_kb.service.offered", apart)


@pytest.fixture
def no_sync_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sync request answers at once, its run `queued`. Requested before the client is built, which reads it."""
    monkeypatch.setenv("OPS_KB_SYNC_WAIT_S", "0")


async def first_try_failed(client: httpx.AsyncClient, source_id: str, **request: Any) -> dict[str, Any]:
    """Sync now, then the run once its first try has failed in a way that may pass and it waits for the next. Needs
    `no_sync_wait`."""
    asked = await client.post(f"/v1/sources/{source_id}/sync", **request)
    assert asked.status_code == 202, asked.text
    run: dict[str, Any] = asked.json()["data"]
    for _ in range(1500):
        run = (await client.get(f"/v1/sync-runs/{run['id']}")).json()["data"]
        if run["status"] == "queued" and run.get("nextTryAt"):
            return run
        await asyncio.sleep(0.02)
    raise AssertionError(f"the try never ended: {run}")


async def refreshed(client: httpx.AsyncClient, kb_id: str, route: str = "refresh") -> list[dict[str, Any]]:
    """The knowledge base's Refresh, or its retry-failed, when every run ends within the request's wait: 200 with the
    ended run of each source."""
    asked = await client.post(f"/v1/knowledge-bases/{kb_id}/{route}")
    assert asked.status_code == 200, asked.text
    runs = asked.json()["data"]
    assert not [r for r in runs if r["status"] in ("queued", "running")], runs
    return runs


async def documents_added(client: httpx.AsyncClient, kb_id: str, file_ids: list[str]) -> dict[str, Any]:
    """Files added to a knowledge base, answered 200 with the ended run that read them."""
    asked = await client.post(f"/v1/knowledge-bases/{kb_id}/documents", json={"fileIds": file_ids})
    assert asked.status_code == 200, asked.text
    added = asked.json()["data"]
    assert added["run"]["status"] not in ("queued", "running"), added
    return added


def kb_client(
    engine: AsyncEngine,
    tenant: str,
    email: str = "james@harborpine.example",
    files: FileIntake | None = None,
    *,
    admin: bool = False,
    agents: AgentDirectory | None = None,
    readings: Readings | None = None,
    embedder: Embedder | None = None,
    ai_clients: AiClients | None = None,
    query_model: QueryModel | None = None,
    people: PeopleDirectory | None = None,
) -> httpx.AsyncClient:
    """kb-service as the dev user `email` in `tenant`; each test runs on its own tenant's rows and its own files."""
    auth = Auth.for_dev(Settings(), audience="kb", name=email.split("@", maxsplit=1)[0], email=email, tenant_id=tenant)
    intake = files or KnowledgeFiles(Path(mkdtemp(prefix="kb-files-")))
    app = create_kb_app(
        engine,
        auth=auth,
        files=intake,
        agents=agents or StaticAgents(),
        people=people,
        readings=readings or LocalReadings(intake),
        embedder=embedder,
        ai_clients=ai_clients,
        query_model=query_model,
    )
    if admin:
        # Dev sign-in carries no roles, and `can()` passes the dev caller as it would a team admin.
        async def as_admin(p: CurrentPrincipal) -> Who:
            return Who(tenant_id=p.tenant_id, email=p.email, team_id=p.team_id, caller=p)

        app.dependency_overrides[who] = as_admin
    # Every JSON response is checked against the app's own OpenAPI document.
    hooks = {"response": [response_checker(app)]}
    client = Serving(app, base_url="http://kb", event_hooks=hooks)
    intakes[client] = intake
    return client


@pytest.fixture
def tenant() -> str:
    return f"t_{uuid4().hex[:10]}"


@pytest.fixture
async def client(engine: AsyncEngine, tenant: str, tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path)) as c:
        yield c
