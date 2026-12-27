"""kb-service in-process on the compose PostgreSQL (`make db-up`), migrated by its own chain, and on a scratch SQL
Server database holding the chain's golden DDL when OPS_MSSQL_SERVER and MSSQL_SA_PASSWORD are set
(ops_store.testing). The store, isolation and outbox tests in BOTH_DATABASES run on both; the rest read the
PostgreSQL-only search lanes or have not been run on SQL Server yet, and run on PostgreSQL alone."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractAsyncContextManager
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
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ops_identity import Auth, CurrentPrincipal
from ops_kb import app as kb_app
from ops_kb.agents import AgentDirectory, StaticAgents
from ops_kb.ai import AiClients
from ops_kb.app import create_kb_app, who
from ops_kb.embedding import Embedder
from ops_kb.files import FileIntake, KnowledgeFiles
from ops_kb.people import PeopleDirectory
from ops_kb.query_steps import QueryModel
from ops_kb.readings import Readings
from ops_kb.service import Who
from ops_kb.store import knowledge
from ops_service_kit.contract import response_checker
from ops_service_kit.settings import Settings
from ops_service_kit.testdb import isolate_from_stack, refusal, unanswered_endpoints, use_worker_database
from ops_store import hang_watch, isolation
from ops_store.testing import DATABASES, NO_SQL_SERVER, postgresql_only, sql_server_schema

from .readings_fake import LocalReadings

ROOT = Path(__file__).parents[1]
# The test files that run on SQL Server too; the store-mssql job in .github/workflows/ci.yml runs the same list.
BOTH_DATABASES = frozenset(
    {
        "test_word_search.py",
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
        "test_durable_jobs.py",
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
    }
)


def pytest_configure(config: pytest.Config) -> None:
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


@pytest.fixture
def searches(engine: AsyncEngine) -> bool:
    """Whether this database has the keyword lane to ask; a test asserts the rest of its rule either way."""
    return engine.dialect.name == "postgresql"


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


async def _tenants(engine: AsyncEngine) -> set[str]:
    """Every tenant with a row in the database."""
    async with engine.connect() as c:
        return set((await c.execute(sa.union(*[sa.select(t.c.tenant_id) for t in TENANT_TABLES]))).scalars())


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    """An engine on the suite's database. The tenants a test made are deleted when it ends: the schedule, the job
    worker, the relay and embedding serve every tenant, so rows left behind are work a later test's loop does first."""
    engine = create_async_engine(database_url)
    # The files run on SQL Server drive their own passes, and the deletes were never run there.
    cleans = engine.dialect.name == "postgresql"
    before = await _tenants(engine) if cleans else set[str]()
    yield engine
    if cleans and (made := await _tenants(engine) - before):
        async with engine.begin() as c:
            for table in reversed(TENANT_TABLES):
                await c.execute(table.delete().where(table.c.tenant_id.in_(made)))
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
