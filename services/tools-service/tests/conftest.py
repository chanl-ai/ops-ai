"""tools-service against the compose PostgreSQL (`make db-up`), on the test database `make test` migrates. Each test
works in its own tenant, so tests never see each other's modules."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from ops_agents.activities.catalog import Catalog, load_catalog
from ops_email import MemorySender
from ops_identity import Auth, Identity, dev_service_signer
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_policy import CredentialStore
from ops_service_kit import opa_server
from ops_service_kit.contract import response_checker
from ops_service_kit.credentials import credential_store
from ops_service_kit.flags import Flags
from ops_service_kit.logging import quiet_request_logs
from ops_service_kit.settings import Settings
from ops_service_kit.testapps import released_apps
from ops_service_kit.testdb import isolate_from_stack, refusal, use_worker_database
from ops_store import background, hang_watch, isolation
from ops_store.database import open_database
from ops_store.testing import DATABASES, NO_SQL_SERVER, postgresql_only, sql_server_schema
from ops_tools.app import create_gateway_app
from ops_tools.approvals import StaticReviewApprovals
from ops_tools.apps import Apps, apps_router
from ops_tools.auth import Authenticator, Tokens
from ops_tools.auth.discovery import Discovery
from ops_tools.catalog_routes import catalog_router
from ops_tools.connections.connect_links import ConnectLinks
from ops_tools.connections.routes import accounts_router
from ops_tools.connections.service import ConnectionService
from ops_tools.egress import EgressPolicy
from ops_tools.egress_routes import egress_router
from ops_tools.mcp_links import mcp_links_router
from ops_tools.mock_routes import mocks_router
from ops_tools.modules.directory import Directory
from ops_tools.modules.policy import OwnRequests, WriteApprovals
from ops_tools.modules.routes import executions_router, modules_router
from ops_tools.modules.seed import catalog_titles, load
from ops_tools.modules.service import ModuleService
from ops_tools.modules.workflows import StaticWorkflows, WorkflowDirectory
from ops_tools.opa import OpaClient
from ops_tools.plugins.host import PluginHost
from ops_tools.plugins.routes import plugins_router
from ops_tools.registry import ToolRegistry
from ops_tools.secrets import SecretResolver
from ops_tools.secrets.routes import secrets_router
from ops_tools.send_policy_routes import send_policy_router
from ops_tools.store import CallLog
from ops_tools.store.catalog import ToolCatalog
from ops_tools.store.connections import ConnectionStore, connection_tokens
from ops_tools.store.egress import EgressStore
from ops_tools.store.mcp_links import McpLinks
from ops_tools.store.mocks import MockStore
from ops_tools.store.modules import ModuleStore
from ops_tools.store.secrets import SecretStore
from ops_tools.store.send_policies import SendPolicies
from ops_tools.store.tenancy import ROLE
from ops_tools.tools import LocalToolRunner

from .fake_mcp import tools as fake_tools
from .fake_upstream import SlowAware, fake_bank
from .service_clients import fake_service

# agents-service's fixture catalogue, which these tests run the gateway on; the services read their own seed/.
AGENTS_FIXTURES = Path(__file__).resolve().parents[2] / "agents-service" / "tests" / "fixtures" / "seed"

FIXTURES = Path(__file__).parent / "fixtures"
# This process's own OPA, never the shared one on :8181, whose key and policy any tools-service start rewrites.
OPA_URL = opa_server.session_url()


def credentials() -> CredentialStore:
    """The credential store the app under test puts and reads values through, chosen from the settings as the service
    chooses it; a test that plants or reads a value goes through it too, so the suite runs on any adapter."""
    return credential_store(Settings())


def opa_client() -> httpx.AsyncClient:
    """The tests' client for the stack's OPA. Generous on reads: the app's start-up PUTs the review key there, and on a
    loaded machine (image builds running) OPA took past httpx's 5 s default, failing tests in setup."""
    return httpx.AsyncClient(base_url=OPA_URL, timeout=httpx.Timeout(5.0, read=30.0))


REVIEW_KEY = "test-review-key"
# The people agents-service's review rows record as approvers, for the tests that mint (`StaticReviewApprovals`).
RECORDED_APPROVERS = ("m.okafor@bank.test", "j.richardson@bank.test")
# One instance for every app, so a test can set the person the record names (`asked_by`) with monkeypatch.
RECORDED_REVIEW = StaticReviewApprovals(RECORDED_APPROVERS)
# Where a connection's sign-in returns: the console's page, which the tests stand in for.
CONSOLE_URL = "https://console.bank.test"

# Tests call the fake upstreams with their own httpx clients, outside the gateway app; their request lines would
# carry resolved secrets into the captured logs that test_workbench_runs scans.
quiet_request_logs()


def pytest_configure(config: pytest.Config) -> None:
    use_worker_database()
    hang_watch.register(config)
    isolate_from_stack()
    # Before any fixture or migration: the test database only, never the live one (ops_service_kit.testdb).
    if (why := refusal(Settings().database_url, os.environ.get("OPS_TEST_DATABASE_URL"))) is not None:
        pytest.exit(why, returncode=4)
    config.addinivalue_line("markers", "postgresql_only(why): runs on PostgreSQL only, for the reason given")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    keep, dropped = postgresql_only(items)
    if dropped:
        config.hook.pytest_deselected(items=[i for i in items if i not in keep])
        items[:] = keep
        terminal = config.pluginmanager.get_plugin("terminalreporter")
        for nodeid, why in dropped:
            if terminal is not None:
                terminal.write_line(f"postgresql only: {nodeid}: {why}")


@pytest.fixture(autouse=True)
async def _background_supervisor() -> AsyncIterator[None]:
    """The lifespan's supervisor, which an ASGI test client never enters: a sign-in starts its account's test on it
    (background.start), and leaving it cancels what still runs."""
    async with background.supervisor():
        yield


@pytest.fixture(autouse=True)
def _no_dev_egress_resolve(monkeypatch: pytest.MonkeyPatch) -> None:
    """A dev .env maps a fake bank's name with OPS_EGRESS_RESOLVE, which Settings refuses outside dev; tests build their
    own resolution and never read the stack's."""
    monkeypatch.delenv("OPS_EGRESS_RESOLVE", raising=False)


@pytest.fixture
async def signs_out_after(engine: AsyncEngine, tenant: str) -> AsyncIterator[list[str]]:
    """Removes the test's sign-ins when it ends, passed or failed: the keep-alive pass reads every tenant's, so one left
    due is refreshed, and counted, by a later test's pass. A test with a second tenant adds it to the list."""
    tenants = [tenant]
    yield tenants
    for each in tenants:
        # A scoped transaction sends the workspace; on a plain connection SQL Server's row policy would hide every row.
        with isolation.tenant_wide("TESTS", tenant_id=each):
            async with isolation.isolated_tx(engine, role=ROLE) as c:
                await c.execute(connection_tokens.delete().where(connection_tokens.c.tenant_id == each))


@pytest.fixture(autouse=True)
def _acting_for_the_tests_tenant(request: pytest.FixtureRequest) -> Iterator[None]:
    """The connection store runs each transaction as the caller's tenant and team; a test that drives the store,
    Tokens or the Authenticator itself, with no request in between, acts for every team of its own tenant. A test
    proving the team boundary enters `isolation.scope` inside this."""
    if "tenant" not in request.fixturenames:
        yield
        return
    with isolation.tenant_wide("TESTS", tenant_id=request.getfixturevalue("tenant")):
        yield


@pytest.fixture
def seed() -> dict[str, Any]:
    # A fresh copy per test: a test that edits the seed (a module, an approval) never changes the next test's.
    return json.loads((FIXTURES / "tool_modules.json").read_text())


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    e = create_async_engine(Settings().database_url)
    yield e
    await e.dispose()


@pytest.fixture(scope="session", params=DATABASES)
def database_url(request: pytest.FixtureRequest) -> Iterator[str]:
    """The test database on PostgreSQL, and a scratch SQL Server database holding the tools chain's golden DDL when
    OPS_MSSQL_SERVER and MSSQL_SA_PASSWORD are set (ops_store.testing). The store, isolation and module removal tests
    ask for it, through `both_engine`; the other route tests stay on PostgreSQL."""
    if request.param == "postgresql":
        yield Settings().database_url
        return
    with sql_server_schema("tools", os.environ.get("OPS_MSSQL_SERVER"), os.environ.get("MSSQL_SA_PASSWORD")) as url:
        if url is None:
            pytest.skip(NO_SQL_SERVER)
        yield url


@pytest.fixture
async def both_engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    """An engine on each database in turn; a file overrides `engine` with it to run its tests on both."""
    e = open_database(database_url)
    yield e
    await e.dispose()


@asynccontextmanager
async def setup_tx(engine: AsyncEngine, tenant: str, team: str) -> AsyncGenerator[AsyncConnection]:
    """A transaction that writes a test's own rows past the row policies. PostgreSQL's database owner bypasses row
    security; SQL Server applies its security policies to every user, so there the rows are written in the tenant
    and team they carry."""
    if engine.dialect.name != "mssql":
        async with engine.begin() as c:
            yield c
        return
    with isolation.scope(tenant, team):
        async with isolation.isolated_tx(engine, role=ROLE) as c:
            yield c


@pytest.fixture
def store(engine: AsyncEngine) -> ModuleStore:
    return ModuleStore(engine)


@pytest.fixture
def tenant() -> str:
    return f"t_{uuid4().hex[:10]}"


class FakeReviews:
    """agents-service's Reviews for tests that do not run it: records each review opened and gives it an id.
    agents-service's own tests cover who may open and decide."""

    def __init__(self) -> None:
        self.opened: list[dict[str, Any]] = []
        self.hosts: list[dict[str, Any]] = []

    async def open(self, credentials: dict[str, str], **kw: Any) -> str:
        self.opened.append({"credentials": credentials, **kw})
        return f"TMP-{1000 + len(self.opened)}"

    async def open_host(self, credentials: dict[str, str], **kw: Any) -> dict[str, Any]:
        """A held host's task as agents-service answers it: the one already asked for the host, else a new one."""
        held = next((h for h in self.hosts if h["host"] == kw["host"]), None)
        if held is None:
            held = {"id": f"EGH-{1001 + len(self.hosts)}", "status": "pending", **kw}
            self.hosts.append(held)
        return held


@dataclass
class Api:
    client: httpx.AsyncClient
    tenant: str
    engine: AsyncEngine | None = None  # set by the `api` fixture, for looking up a seeded module's team

    async def team_of(self, module_id: str) -> str | None:
        assert self.engine, "this Api was built without its engine"
        return await team_of(self.engine, self.tenant, module_id)

    async def run_headers(self, tool: str) -> dict[str, str]:
        """The service token of a run of the team that owns `tool`'s module."""
        assert self.engine, "this Api was built without its engine"
        return await owner_headers(self.engine, self.tenant, tool)

    async def call(
        self, method: str, path: str, *, user: str | None = None, team: str | None = None, **kw: Any
    ) -> httpx.Response:
        headers = {
            **({"X-Dev-User": user} if user else {}),
            **({"X-Team-Id": team} if team else {}),
            **kw.pop("headers", {}),
        }
        return await self.client.request(method, f"/v1/tool-modules{path}", headers=headers, **kw)

    async def discovered(self, source: dict[str, Any], **kw: Any) -> dict[str, Any]:
        """POST /discover, then every page of its operations: the discovery's meta with `operations` as one list."""
        r = await self.call("POST", "/discover", json=source, **kw)
        assert r.status_code == 200, r.text
        found: dict[str, Any] = r.json()["data"]
        ops: list[dict[str, Any]] = []
        page = 1
        while True:
            params = {"page": page, "pageSize": 100}
            r = await self.call("GET", f"/discoveries/{found['id']}/operations", params=params, **kw)
            assert r.status_code == 200, r.text
            ops += r.json()["data"]["data"]
            if page >= r.json()["data"]["pagination"]["totalPages"]:
                return {**found, "operations": ops}
            page += 1

    async def decide(self, module: str, decision: str = "approved", reason: str | None = None) -> httpx.Response:
        """Decides the module's open review as Reviews would, with agents-service's token."""
        detail = (await self.call("GET", f"/{module.lstrip('/')}")).json()["data"]
        v = next(x for x in detail["versions"] if x["status"] == "in_review")
        body = {
            "requestId": v["reviewId"],
            "version": v["version"],
            "decision": decision,
            "reason": reason,
            "by": "Nadia Petrov",
        }
        return await self.call(
            "POST", f"/{module.lstrip('/')}/review-decisions", json=body, headers=service_headers(self.tenant)
        )


@pytest.fixture(scope="session")
def local_catalog() -> Catalog:
    """agents-service's fixture catalogue, which the local runner runs; tests take it here, never from ops_agents."""
    return load_catalog(AGENTS_FIXTURES)


@pytest.fixture(scope="session")
def catalog_tools() -> list[dict[str, Any]]:
    """agents-service's fixture tools, minus its stand-ins for the fake bank's operations: a tenant here
    imports the bank's document itself, and an operation name held by another module refuses the import."""
    tools: list[dict[str, Any]] = json.loads((AGENTS_FIXTURES / "tools.json").read_text())
    return [t for t in tools if t.get("server") != "Harbor & Pine Core Banking"]


def test_auth(settings: Settings, tenant: str, user: str, *, dev: bool) -> Auth:
    """The shared auth on this test's tenant: dev's fixed user, or production, where dev headers are refused and only
    a service token is accepted."""
    if dev:
        # The dev caller carries OPS_DEV_POLICIES as the served app's dev identity does.
        return Auth.for_dev(
            settings, audience="tools", name=user, email=user, tenant_id=tenant, policies=settings.dev_policies
        )
    dev_only = Auth.for_dev(settings, audience="tools", name=user, email=user, tenant_id=tenant)
    return Auth(Identity(audience="tools", jwks=no_keys, introspect=no_api_keys), dev_only.services)


async def no_keys() -> dict[str, Any]:
    return {"keys": []}


async def no_api_keys(_key: str) -> dict[str, Any] | None:
    return None


async def team_of(engine: AsyncEngine, tenant: str, module_id: str) -> str | None:
    """The team that owns a seeded module: a list or name lookup names it, as a request with no team sees only
    workspace-level modules."""
    module = await ModuleStore(engine).get(tenant, module_id)
    assert module
    return module["team_id"]


def service_headers(
    tenant: str, service: str = "agents", scopes: list[str] | None = None, team: str | None = None
) -> dict[str, str]:
    """A calling service's Ed25519 token for tools-service (dev key), naming the tenant it calls for, and the team
    when the request has one (a list or name lookup with none shows only workspace-level modules); agents-service
    claims `tools:view` for the grantable operations unless `scopes` says otherwise."""
    claimed = scopes if scopes is not None else (["tools:view"] if service == "agents" else [])
    token = service_token(
        dev_service_signer(),
        service=service,
        audience="tools",
        tenant_id=tenant,
        scopes=claimed,
        team_id=team,
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


async def owner_headers(engine: AsyncEngine, tenant: str, tool: str) -> dict[str, str]:
    """The calling service's token for a run of the team that owns `tool`'s module: a call or a decision with no team
    reaches workspace-level modules only."""
    found = await ModuleStore(engine).operation_named(tenant, tool, None)
    return service_headers(tenant, team=found[0]["team_id"] if found else None)


async def team_credential(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    app: str,
    client_id: str = "app",
    client_secret: str = "team-app-secret",
    **more: Any,
) -> str:
    """The team's own OAuth client of `app` (`plugin:<id>`), made under Credentials with no account; its id, which a
    turn-on or a new account names as credentialId."""
    body = {"app": app, "clientId": client_id, "clientSecret": client_secret, **more}
    r = await client.post("/v1/app-credentials", json=body, headers=headers)
    assert r.status_code == 201, r.text
    return str(r.json()["data"]["id"])


async def grant(engine: AsyncEngine, tenant: str, module_id: str, approval_id: str) -> None:
    """Test setup: a workflow's access request approved, as its system workflow's apply step would leave it (that path
    is tested in test_apply_tool_access and agents-service's gateway tests)."""
    store = ModuleStore(engine)
    m = await store.get(tenant, module_id)
    assert m is not None
    a = next(x for x in m["approvals"] if x["id"] == approval_id)
    a.update(status="approved", decided_by="Maya Okafor", decided_at=datetime.now(UTC))
    await store.put(m, expected_revision=m["revision"])


class EveryoneDecides:
    """platform-service's access check for the dev caller, who holds every cell (register E09) and so Approvals
    decide: an asker deciding their own request is allowed. A test about refusal passes its own `own_requests`."""

    async def post(self, path: str, json: Any = None, *, tenant: str, team: str | None = None) -> Any:
        assert path == "/v1/access/check", path
        return {"allowed": True, "refusedBy": None}


def nothing_saved() -> WriteApprovals:
    """The approval settings of a team that saved none, as platform-service answers them: every write without its own
    answer runs. Without a reader the rules cannot be read and the gateway refuses every write."""

    def empty(request: httpx.Request) -> httpx.Response:
        key = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"success": True, "data": {"key": key, "value": {}}})

    return WriteApprovals(fake_service(empty, "platform", ["settings:view"]))


def build_app(
    engine: AsyncEngine,
    seed: dict[str, Any],
    tenant: str,
    *,
    opa: httpx.AsyncClient | None = None,
    upstream: httpx.AsyncClient | None = None,
    dev: bool = True,
    auth: Auth | None = None,
    workflows: WorkflowDirectory | None = None,
    reviews: Any = None,
    publish_policy: Any = None,
    cases: Any = None,
    write_approvals: Any = None,
    send_check: Any = None,
    mcp: bool = False,
    flags: Flags | None = None,
    new_hosts: Any = None,
    install_clients: Any = None,
    plugins: PluginHost | None = None,
    users: Any = None,
    code: Any = None,
    own_requests: Any = None,
    platform: Any = None,
) -> FastAPI:
    """The gateway app as __main__ builds it, on the tenant's registry. `opa` defaults to an address nothing answers,
    for tests that never reach a decision; `upstream` is what http operations call. `mcp` serves /mcp: its SDK manager
    runs a task group that must be left in the task that entered it, so a test using it enters the lifespan itself,
    never in a fixture whose teardown runs in another task. `flags` default to `mcp_gateway` on when `mcp` is
    asked for. `new_hosts` is the account's egressNewHosts policy (anything with `async mode(tenant)`);
    `install_clients` the install config's OAuth client per plugin (Ops AI's app). `plugins` mounts the plugin
    routes and serves plugin calls as __main__ does; `users` answers who uses an app's tools."""
    settings = Settings()
    catalog = load_catalog(AGENTS_FIXTURES)
    directory = Directory.from_seed(seed, datetime.now(UTC))
    store, calls = ModuleStore(engine), CallLog(engine)
    policy = EgressPolicy(EgressStore(engine), new_hosts=new_hosts)
    vault = credentials()
    resolver = SecretResolver(SecretStore(engine), vault)
    connections = ConnectionStore(engine, install_clients)
    tokens = Tokens(connections, vault, upstream, policy)
    authenticator = Authenticator(connections, resolver, tokens, ConnectLinks(connections, CONSOLE_URL))
    service = ModuleService(
        store,
        directory,
        calls,
        egress=policy,
        http=upstream,
        secrets=resolver,
        workflows=workflows or StaticWorkflows(seed.get("workflows", [])),
        reviews=reviews or FakeReviews(),
        publish_policy=publish_policy,
        auth=authenticator,
    )
    accounts = ConnectionService(
        connections,
        resolver,
        vault,
        tokens,
        directory,
        egress=policy,
        console_url=CONSOLE_URL,
        discovery=Discovery(upstream, policy) if upstream is not None else None,
        auth=authenticator,
        http=upstream,
        on_token=plugins.on_token if plugins else None,
        plugin_settings=plugins.account_settings if plugins else None,
        sign_in_errors=plugins.sign_in_error if plugins else None,
        on_signed_in=plugins.on_signed_in if plugins else None,
    )
    tokens.plugin_hosts = plugins.connection_hosts if plugins else None
    accounts.app_display = plugins.display_of if plugins else None
    accounts.sign_in_scopes = plugins.sign_in_scopes if plugins else None
    accounts.hosts = service
    # As the service wires them (__main__): a plugin tool's title, its team's account and whether its address waits.
    service.titles = plugins.title_of if plugins else None
    store.titles = catalog_titles(plugins.title_of if plugins else None)
    tool_catalog = ToolCatalog(engine)
    tool_catalog.titles = store.titles
    service.team_connections = plugins.team_connection if plugins else None
    service.installed_plugins = (lambda: sorted(plugins.plugins)) if plugins else None
    service.awaits_sign_in = plugins.awaits_sign_in if plugins else None
    apps = Apps(accounts, store, plugins, service, users)
    plugin_routes = (
        [plugins_router(apps.plugin_accounts, directory, users=users, hosts=service)] if apps.plugin_accounts else []
    )
    registry = ToolRegistry(catalog, store, plugins, connections)
    links = McpLinks(engine)
    runner = LocalToolRunner(catalog, MemorySender(), cases=cases, decisions=service)
    # The client the apply_risk_review tool hands a decision back to AI Risk with, set as __main__ wires its own.
    runner.platform = platform  # pyright: ignore[reportAttributeAccessIssue]
    return create_gateway_app(
        opa=OpaClient(opa or httpx.AsyncClient(base_url="http://opa.invalid")),
        registry=registry,
        links=links,
        plugins=plugins,
        log=calls,
        runner=runner,
        review_key=REVIEW_KEY,
        auth=auth or test_auth(settings, tenant, seed["currentUser"], dev=dev),
        routers=(
            modules_router(service, directory),
            executions_router(service, directory),
            egress_router(EgressStore(engine)),
            catalog_router(tool_catalog),
            secrets_router(resolver, modules=ModuleStore(engine), credentials=connections),
            send_policy_router(SendPolicies(engine), directory),
            mcp_links_router(links, registry, directory, settings.tools_public_url),
            mocks_router(MockStore(engine), ModuleStore(engine), directory),
            accounts_router(accounts, directory),
            apps_router(apps, directory),
            *plugin_routes,
        ),
        http_client=upstream,
        egress=policy,
        secret_resolver=resolver,
        write_approvals=write_approvals or nothing_saved(),
        send_check=send_check,
        authenticator=authenticator,
        directory=directory if mcp else None,
        flags=flags if flags is not None else Flags(frozenset({"mcp_gateway"}) if mcp else frozenset()),
        modules=service,
        code=code,
        review_approvals=RECORDED_REVIEW,
        own_requests=own_requests if own_requests is not None else OwnRequests(cast(Any, EveryoneDecides())),
    )


@pytest.fixture(params=[True], ids=["dev"])
def dev(request: pytest.FixtureRequest) -> bool:
    """Whether the app runs as in dev, where X-Dev-User is honoured; a test parametrizes it to run as production."""
    return bool(request.param)


@pytest.fixture
async def api(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]], dev: bool
) -> AsyncIterator[Api]:
    """A seeded tenant behind the real routes; every JSON response is checked against openapi.json's schemas."""
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    app = build_app(engine, seed, tenant, dev=dev)
    hooks = {"response": [response_checker(app)]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://tools", event_hooks=hooks
    ) as c:
        yield Api(c, tenant, engine)


@dataclass
class Bank:
    api: Api
    received: list[dict[str, Any]]
    mcp_tools: list[dict[str, Any]]
    silent: set[str]  # the MCP methods the fake server never answers


@pytest.fixture
async def bank(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> AsyncIterator[Bank]:
    """A seeded tenant whose outbound requests go to the in-process fake bank, with OPA from the compose stack."""
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    mcp_tools = fake_tools()
    fake, received = fake_bank(mcp_tools)
    silent: set[str] = set()
    async with (
        opa_client() as opa,
        httpx.AsyncClient(transport=SlowAware(httpx.ASGITransport(app=fake), silent)) as upstream,
    ):
        app = build_app(engine, seed, tenant, opa=opa, upstream=upstream)
        hooks = {"response": [response_checker(app)]}
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://tools", event_hooks=hooks
            ) as client,
        ):
            yield Bank(Api(client, tenant, engine), received, mcp_tools, silent)


@pytest.fixture
def bank_api(bank: Bank) -> Api:
    return bank.api


@pytest.fixture
def received(bank: Bank) -> list[dict[str, Any]]:
    return bank.received


@pytest.fixture
def gateway_call(bank: Bank, engine: AsyncEngine) -> Any:
    """Publishes the tenant's document-service draft, then calls one of its tools through /v1/calls."""

    async def call(tool: str, args: dict[str, Any]) -> httpx.Response:
        store = ModuleStore(engine)
        m = await store.get(bank.api.tenant, "mod_document_service")
        assert m is not None
        if m["status"] != "published":
            await store.put({**m, "status": "published"}, expected_revision=m["revision"])
        body = {"tool": tool, "input": args, "key": "s1", "runContext": {"act": "workflow:dispute_email"}}
        return await bank.api.client.post(
            "/v1/calls", json=body, headers=service_headers(bank.api.tenant, team=m["team_id"])
        )

    return call


@pytest.fixture(autouse=True)
def _release_apps() -> Iterator[None]:
    yield from released_apps()
