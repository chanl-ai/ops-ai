"""`uv run python -m ops_tools`: the tool gateway on settings.gateway_port (8720), deciding with OPA at opa_url, with
the tool-module registry at /v1/tool-modules. In dev the registry is seeded with the console's modules."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import FastAPI

from ops_access.platform_events import platform_events_router
from ops_agents.activities.catalog import load_catalog
from ops_documents_client import DocumentsClient
from ops_email import EmailProviders
from ops_files_client import FilesClient
from ops_identity import Auth, ServiceClient, collector_client, service_signer
from ops_identity.fastapi import DEV_TENANT
from ops_service_kit.credentials import credential_store
from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger
from ops_service_kit.model_calls import ModelCalls
from ops_service_kit.serve import Listener, Parts, Service
from ops_service_kit.serve import main as start
from ops_service_kit.settings import Settings
from ops_store.audit import AUDIT_SCOPE
from ops_store.background import run_sweep
from ops_store.database import Database, open_database
from ops_store.outbox import run_relay
from ops_store.schema_version import require_current_schema

from .app import create_gateway_app
from .approvals import AgentsReviewApprovals
from .apps import Apps, apps_router
from .auth import Authenticator, Tokens
from .auth.discovery import Discovery
from .catalog_routes import catalog_router
from .code_runs import CodeExecutor, code_signer
from .connections.connect_links import ConnectLinks
from .connections.keepalive import SignInKeepalive, keep_signed_in
from .connections.routes import accounts_router
from .connections.service import ConnectionService
from .defaults import catch_up_at_start
from .egress import EgressPolicy, NewHosts, OverrideResolver, egress_client, egress_transport
from .egress_routes import egress_router
from .expression_routes import expressions_router
from .file_tools import FileTools
from .graph_mailbox import cursor_key, graph_clients
from .header_keys import move_at_start
from .knowledge_tools import KnowledgeSearch
from .mailboxes import MailboxSenders, mailboxes_router
from .mcp_links import mcp_links_router
from .mcp_server import acting_for_tokens, platform_tools
from .mock_routes import mocks_router
from .modules.directory import Directory
from .modules.policy import CheckBeforeSend, OwnRequests, PublishPolicy, WorkspacePeople, WriteApprovals
from .modules.review_handoff import keep_handing_over
from .modules.reviews import Reviews
from .modules.routes import executions_router, modules_router
from .modules.seed import catalog_titles, load
from .modules.service import ModuleService
from .modules.tool_users import AgentsToolUsers
from .modules.workflows import AgentsWorkflows
from .opa import OpaClient
from .platform_events import member_removed_handlers, team_created_handlers
from .plugins.host import PluginHost
from .plugins.routes import plugins_router
from .plugins.templates import ServiceCopies, plugin_templates_router
from .registry import ToolRegistry
from .secrets import SecretResolver
from .secrets.routes import secrets_router
from .send_check import SendCheck
from .send_policy_routes import send_policy_router
from .store import CallLog
from .store.catalog import ToolCatalog
from .store.connections import ConnectionStore
from .store.egress import EgressStore
from .store.mcp_links import McpLinks
from .store.mocks import MockStore
from .store.modules import ModuleStore
from .store.plugin_bindings import PluginBindings
from .store.relay import KEY as RELAY_KEY
from .store.relay import tools_relay
from .store.review_handoffs import ReviewHandoffs
from .store.secrets import AUDIT_RETENTION, AUDIT_SWEEP, SecretStore
from .store.send_policies import SendPolicies
from .store.team_defaults import TeamDefaults
from .tools import LocalToolRunner

# This service's own migration chain: it starts only on a database that records the chain's head.
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"

log = get_logger("ops_tools")


def _seed_file(settings: Settings) -> Json:
    return json.loads(settings.tools_seed_file.read_text())


async def _dev_seed(settings: Settings) -> None:
    if settings.environment == "dev":
        # Without the agents' fixture catalogue: seeded operations run from their stubs (or their endpoints once
        # connected), and no "Runtime demo tools" module offers the fixture tools to agents.
        await _seed(settings, _seed_file(settings), None)


async def _seed(settings: Settings, seed: Json, catalog: list[Json] | None) -> None:
    engine = open_database(settings.database_url)
    try:
        # The dev seed's modules belong to the tenant dev sign-in acts in.
        added = await load(ModuleStore(engine), seed, tenant_id=DEV_TENANT, now=datetime.now(UTC), catalog=catalog)
    finally:
        await engine.dispose()
    log.info("tool_modules_seeded", added=added)


def endpoints(settings: Settings) -> Sequence[str]:
    # agents-service says who uses a tool; files-service and documents-service are read by the file tools.
    # platform-service holds the team rules every write is decided by: outside dev it must be named, and in dev
    # without it every write is refused (approval_rules_unavailable).
    policies = ("platform",) if settings.environment != "dev" else ()
    return ("agents", "documents", "files", *policies, *settings.identity_endpoints)


@asynccontextmanager
async def build(settings: Settings) -> AsyncGenerator[Parts]:
    engine = open_database(settings.database_url)
    try:
        yield Parts(listeners=(Listener(_app(settings, engine), settings.gateway_port),))
    finally:
        await engine.dispose()


def _app(settings: Settings, engine: Database) -> FastAPI:
    catalog = load_catalog(settings.seed_dir)
    seed = _seed_file(settings)
    directory = Directory.from_seed(seed, datetime.now(UTC))
    store, calls = ModuleStore(engine), CallLog(engine)

    def client(audience: str, base_url: str, scopes: list[str] | None = None) -> ServiceClient:
        """This service's calls to another; each names the tenant (and team) it acts for."""
        http = httpx.AsyncClient(base_url=base_url, timeout=5)
        return ServiceClient.for_settings(settings, http, service="tools", audience=audience, scopes=scopes, timeout=5)

    # Whether a request's asker may decide it themselves, asked of platform-service when it is decided (access:view).
    own_requests = OwnRequests(
        client("platform", settings.platform_url, ["access:view"]) if settings.platform_url else None
    )
    # The account's egressNewHosts policy decides an unlisted host (ask Security, builders, any public host, block).
    new_hosts = (
        NewHosts(client("platform", settings.platform_url, ["settings:view"])) if settings.platform_url else None
    )
    policy = EgressPolicy(EgressStore(engine), OverrideResolver(settings.egress_resolve), new_hosts)
    ca = str(settings.egress_ca_file) if settings.egress_ca_file else None
    # Every secret value is put and read through the credential store; rows keep only its reference.
    credentials = credential_store(settings)
    secrets = SecretResolver(SecretStore(engine), credentials)
    # Connections sign calls in; their token requests go out through the same egress client as calls.
    # Ops AI's own OAuth client per plugin comes from the install config; the store hands it to an account on it.
    connection_store = ConnectionStore(engine, settings.plugin_clients)
    tokens = Tokens(connection_store, credentials, egress_client(policy, ca_file=ca), policy)
    # A call acting for someone who has not signed in hands back a link to the console page that asks them.
    links = ConnectLinks(connection_store, settings.console_url) if settings.console_url else None
    authenticator = Authenticator(connection_store, secrets, tokens, links)
    agents_url = settings.endpoint("agents").base

    # The install's plugins (its plugins folder, OPS_PLUGINS_DIR), read once at start: a failed one is logged
    # (plugin_failed) and left out. With none, the plugin routes are not mounted and calls never reach a plugin.
    plugins = PluginHost.when_on(
        settings,
        store,
        PluginBindings(engine),
        connection_store,
        # The lookup after a plugin's sign-in goes out through the egress client, as any call does.
        http=egress_client(policy, ca_file=ca),
        policy=policy,
    )
    modules = ModuleService(
        store,
        directory,
        calls,
        egress=policy,
        http=egress_client(policy, ca_file=ca),
        secrets=secrets,
        workflows=AgentsWorkflows(client("agents", agents_url, ["workflows:view"])),
        # tools:publish: agents-service holds the token sent beside a person's credentials to it with can().
        reviews=Reviews(client("agents", agents_url, ["tools:publish"])),
        # The team's publish-review mode, read from platform-service on each publish so a change applies at once.
        publish_policy=PublishPolicy(client("platform", settings.platform_url, ["settings:view"]))
        if settings.platform_url
        else None,
        own_requests=own_requests,
        auth=authenticator,
    )
    # A plugin's sign-in, token and test requests reach the hosts it declares without the tenant listing them.
    tokens.plugin_hosts = plugins.connection_hosts if plugins else None
    # The call log names a plugin tool by its manifest title.
    modules.titles = plugins.title_of if plugins else None
    # The catalogue events title each tool as the grantable list does (`tool_title`), from the same manifests.
    store.titles = catalog_titles(plugins.title_of if plugins else None)
    tool_catalog = ToolCatalog(engine)
    tool_catalog.titles = store.titles
    # A plugin tool's page names the team's own account of the app.
    modules.team_connections = plugins.team_connection if plugins else None
    modules.awaits_sign_in = plugins.awaits_sign_in if plugins else None
    modules.installed_plugins = (lambda: sorted(plugins.plugins)) if plugins else None
    # send_reply naming a mailbox: the mailbox is read from agents-service as the call's team, its secret is
    # looked up for that team, and its host is dialled at the allow-listed address.
    # Microsoft 365 mailboxes: Graph and its token endpoint, dialled through each tenant's allow-list.
    graph = graph_clients(egress_transport(policy, ca_file=ca), settings.graph_url)
    mailbox_senders = MailboxSenders(
        settings,
        client("agents", agents_url, ["deployments:view"]),
        resolver=secrets,
        egress=policy,
        resend_http=egress_client(policy, ca_file=ca),
        graph=graph,
    )
    connection_service = ConnectionService(
        connection_store,
        secrets,
        credentials,
        tokens,
        directory,
        egress=policy,
        # A sign-in returns to the console's page, which hands the code to this service.
        console_url=settings.console_url,
        # An MCP server's sign-in is found from the server, through the egress client.
        discovery=Discovery(egress_client(policy, ca_file=ca), policy),
        # Test connection signs its read in as a call is, through the same egress client.
        auth=authenticator,
        http=egress_client(policy, ca_file=ca),
        # A plugin's connection takes its instance from the token answer.
        on_token=plugins.on_token if plugins else None,
        plugin_settings=plugins.account_settings if plugins else None,
        # A refused sign-in says what the plugin's sign_in_errors say of its code.
        sign_in_errors=plugins.sign_in_error if plugins else None,
        # A finished sign-in turns the account's app on for its team.
        on_signed_in=plugins.on_signed_in if plugins else None,
    )
    connection_service.app_display = plugins.display_of if plugins else None
    connection_service.sign_in_scopes = plugins.sign_in_scopes if plugins else None
    connection_service.package_checks = plugins.package_checks if plugins else None
    # An MCP server's new host asks Security, as a module's does.
    connection_service.hosts = modules
    tool_users = AgentsToolUsers(client("agents", agents_url, ["agents:view"]))
    modules.users = tool_users
    # An app's Resources tab joins the copies agents-service and documents-service keep, read as the caller's team.
    documents_url = settings.endpoint("documents").base
    resource_copies = ServiceCopies(
        client("agents", agents_url, ["agents:view"]),
        client("documents", documents_url, ["documents:view"]),
        client("kb", settings.kb_url, ["knowledge:view"]) if settings.kb_url else None,
    )
    apps = Apps(connection_service, store, plugins, modules, tool_users)
    # The team's appChanges and appChangesByApp, read from platform-service on each call so a change applies at once;
    # the gateway's calls and the connectors' Reviewed marks read the same. Without platform-service none can be read.
    write_approvals = WriteApprovals(
        client("platform", settings.platform_url, ["settings:view"]) if settings.platform_url else None
    )
    apps.write_approvals = write_approvals
    # A one-person workspace meets no security step until a second person joins or an admin opts in (R-ACCESS-4).
    modules.people = WorkspacePeople(
        client("platform", settings.platform_url, ["settings:view"]) if settings.platform_url else None
    )
    registry = ToolRegistry(catalog, store, plugins, connection_store)
    mcp_links = McpLinks(engine)
    return create_gateway_app(
        opa=OpaClient(httpx.AsyncClient(base_url=settings.opa_url, timeout=5)),
        registry=registry,
        # Each team's MCP links, served at /mcp/{team}/{link} beside the team's whole address.
        links=mcp_links,
        agents_url=agents_url,
        plugins=plugins,
        # A tool page's Real run goes through this gateway's checks.
        modules=modules,
        cursor_key=cursor_key(settings.secrets_key.get_secret_value()),
        # /mcp is served only with the mcp_gateway flag on in the install config.
        flags=settings.feature_flags,
        log=calls,
        # send_reply naming no mailbox sends from the install's own sender (OPS_MAIL_PROVIDER); a missing secret
        # stops start-up here.
        runner=LocalToolRunner(
            catalog,
            EmailProviders.from_settings(settings).sender(),
            mailbox_sender=mailbox_senders.sender,
            cases=client("agents", agents_url, ["cases:view", "cases:create"]),
            decisions=modules,
            # read_file and read_document read through documents-service as the calling team; the document tools call
            # files-service as the person asking.
            file_tools=FileTools(
                FilesClient.from_settings(settings, service="tools", scopes=["files:view"]),
                DocumentsClient.from_settings(settings, service="tools", scopes=["documents:view", "documents:run"]),
                ocr=settings.attachments_ocr,
                people=acting_for_tokens(settings, service_signer(settings), "files"),
                written_wait_s=settings.tools_letter_timeout_s,
            ),
            # search_knowledge searches the calling team's knowledge bases through kb-service.
            knowledge=KnowledgeSearch(client("kb", settings.kb_url, ["knowledge:view"])) if settings.kb_url else None,
            # The Workspace app's tools call the console's routes as the person (mcp_tools.WORKSPACE).
            workspace=platform_tools(settings, agents_url),
            # apply_risk_review hands an AI Risk review's decision back to platform-service (risk:manage).
            platform=client("platform", settings.platform_url, ["risk:manage"]) if settings.platform_url else None,
        ),
        review_key=settings.review_key.get_secret_value(),
        # Every approver a token names has a review row in agents-service, which owns them.
        review_approvals=AgentsReviewApprovals(client("agents", agents_url, ["agents:view"])),
        auth=Auth.from_settings(settings, audience="tools"),
        write_approvals=write_approvals,
        own_requests=own_requests,
        # Check before sending: the team's checkBeforeSend read live, its sending policy here, and the judge on
        # this service's own model key; with no models-service, a team with the setting on has every write wait.
        send_check=SendCheck(
            SendPolicies(engine),
            CheckBeforeSend(client("platform", settings.platform_url, ["settings:view"])),
            ModelCalls(
                httpx.AsyncClient(base_url=settings.models_url, timeout=30), settings.models_key.get_secret_value()
            )
            if settings.models_url and settings.models_key
            else None,
        )
        if settings.platform_url
        else None,
        egress=policy,
        http_client=egress_client(policy, ca_file=ca),
        cors_origins=tuple(settings.cors_origins),
        background=(
            lambda: keep_handing_over(ReviewHandoffs(engine), client("agents", agents_url, ["tools:publish"])),
            # Tool access requests and module reviews start their system workflows through these events; a tool made
            # to ask first at once is written to the account's audit log on platform-service's internal port.
            lambda: run_relay(
                tools_relay(
                    engine,
                    client("agents", agents_url, ["events:emit", "agents:create"]),
                    ServiceClient.for_settings(
                        settings,
                        service="tools",
                        audience="platform",
                        scopes=[AUDIT_SCOPE],
                        endpoint="platform_internal",
                    )
                    if settings.platform_internal is not None
                    else None,
                ),
                key=RELAY_KEY,
                stop=asyncio.Event(),
            ),
            # Every hour: secret use and change rows past their age are deleted.
            lambda: run_sweep(
                AUDIT_SWEEP, lambda: SecretStore(engine).system_tx(AUDIT_RETENTION), stop=asyncio.Event()
            ),
            # Once at start: every team behind this release's defaults version is brought up to date.
            lambda: catch_up_at_start(store, TeamDefaults(engine)),
            # Once at start: a tool's sign-in header saved before they were refused moves to its connection.
            lambda: move_at_start(store, connection_store),
            # Once a day: every sign-in left unused for 20 days is refreshed, so no system ends it for being idle.
            lambda: keep_signed_in(SignInKeepalive(TeamDefaults(engine), connection_store, authenticator)),
        ),
        secret_resolver=secrets,
        authenticator=authenticator,
        directory=directory,
        # Code operations run on runner-service; its calls back are checked with this service's own key.
        code=CodeExecutor(
            ServiceClient.for_settings(
                settings,
                httpx.AsyncClient(base_url=settings.runner_url, timeout=90),
                service="tools",
                audience="runner",
                timeout=90,
            )
            if settings.runner_url
            else None,
            code_signer(settings.secrets_key.get_secret_value()),
        ),
        routers=(
            modules_router(modules, directory),
            executions_router(modules, directory),
            mailboxes_router(settings, secrets, policy, graph),
            egress_router(EgressStore(engine)),
            catalog_router(tool_catalog),
            expressions_router(),
            secrets_router(secrets, modules=store, credentials=connection_store),
            send_policy_router(SendPolicies(engine), directory),
            mcp_links_router(mcp_links, registry, directory, settings.tools_public_url),
            mocks_router(MockStore(engine), store, directory),
            *(
                [
                    plugins_router(
                        apps.plugin_accounts,
                        directory,
                        users=tool_users,
                        hosts=modules,
                    )
                ]
                if apps.plugin_accounts
                else []
            ),
            *([plugin_templates_router(plugins, resource_copies)] if plugins else []),
            accounts_router(connection_service, directory),
            apps_router(apps, directory),
            platform_events_router(
                {
                    **member_removed_handlers(connection_service.store, credentials),
                    **team_created_handlers(store, TeamDefaults(engine), plugins),
                }
            ),
        ),
    )


SERVICE = Service(
    name="tools-service",
    build=build,
    endpoints=endpoints,
    keys=("review_key", "secrets_key"),
    schema=lambda settings: require_current_schema(settings.database_url, MIGRATIONS),
    collector=collector_client,
    seed=_dev_seed,
)


def main() -> None:
    start(SERVICE)


if __name__ == "__main__":
    main()
