"""POST /v1/calls: hash the input, ask OPA, log the decision, and run the tool only when OPA allows it."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, FastAPI, Header, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import Field
from starlette.types import Receive, Scope, Send

from ops_access import Access, can
from ops_contracts.data_class import DataClass
from ops_identity import ACTING_FOR_NO_PERSON, Auth, CurrentService, Principal, install_auth, principal_of
from ops_identity.acting_for import refused as acting_for_refused
from ops_identity.fastapi import Tx
from ops_policy import input_hash
from ops_service_kit.background import BackgroundHealthOut
from ops_service_kit.errors import Forbidden, Unprocessable
from ops_service_kit.flags import Flags
from ops_service_kit.http import (
    ITEM_STREAM,
    Envelope,
    In,
    Json,
    JsonValue,
    Out,
    error_body,
    error_responses,
    install_error_handlers,
    ok,
    operation_id,
)
from ops_service_kit.logging import get_logger
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_store.background import LOCAL as LOCAL_BEATS
from ops_store.background import ProcessReport
from ops_store.background import report as background_report
from ops_store.background import supervisor as background_supervisor
from ops_store.database import reachable

from .approvals import (
    ApprovalIn,
    ApprovalMint,
    ApprovalToken,
    DecideResult,
    ReviewApprovals,
    decide_result,
    require_approve_scope,
)
from .auth import Authenticator
from .code_runs import CodeExecutor, resolve_handles, run_acting_for, run_caller, run_claims, run_grant, run_reader
from .connections.account_events import connected_key_parts
from .egress import EgressPolicy, egress_client
from .environments import RunKind
from .executor import Executor, HttpExecutor
from .gateway_calls import API, WRITES, Allowed, CallRequest, GatewayCalls, Outcome, Refused, team_refusal
from .held_hosts import install_held_hosts
from .knowledge_tools import KnowledgeGrant
from .mcp_server import McpAdapter
from .mocks import MockAnswers
from .modules.directory import Directory, Sees
from .modules.policy import OwnRequests, WriteApprovals, approves_own_writes
from .modules.service import ModuleService
from .opa import POLICY_FILE, OpaClient, PolicyMismatchError, policy_hash, registered_identities
from .plugins.carrier import Carrier, ItemStream
from .plugins.executor import PluginExecutor
from .plugins.host import PluginHost
from .registry import GrantableRow, Resolved, ToolRegistry
from .secrets import SecretResolver
from .send_check import SendCheck
from .store import CallLog
from .store.connections import ConnectionStore, plugin_app
from .store.mcp_links import McpLinks
from .store.mocks import MockStore
from .store.modules import Module
from .store.rate_windows import RateWindows
from .tools import LocalToolRunner, ToolRunner


class ChosenPart(In):
    """The part of a document a chat message is about: its parts, or the part new ones go after."""

    document_id: str = Field(min_length=1, max_length=64)
    pieces: list[str] | None = Field(default=None, max_length=5000)
    after: str | None = Field(default=None, min_length=1, max_length=64)
    # Documents a question offered and the person did not take: no edit of them in this reply.
    not_documents: list[str] | None = Field(default=None, max_length=20)


class RunContext(In):
    """Where the call comes from. Who calls is not here: it is the verified service token's subject (I13)."""

    thread: str | None = None
    step: str | None = None
    act: str | None = None
    # The chat turn and the run the call belongs to, recorded with a document's write; nothing else stands in for them.
    turn: str | None = None
    run: str | None = None
    # The person's message a reply answers, and which of the acting agent's document starts in that reply this is,
    # from 1. With both, a start made again for the message goes on in the document the first one made.
    message: str | None = Field(default=None, min_length=1, max_length=200)
    nth: int | None = Field(default=None, ge=1)
    # What an edit of one document is held to; files-service judges it. Never from the model's input.
    only: ChosenPart | None = None
    # The kind of run the call is made in: live runs send production, everything else test. Absent is test,
    # so a caller that does not say never reaches a live account's write unseen.
    environment: RunKind | None = None
    # The account each app's calls use, app id to account name, as a step, an agent or a chat chose; an app with no
    # entry uses the person's default, else the team's. The call reads its own app's entry.
    accounts: dict[str, Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(default=None, max_length=50)
    # Deprecated: one account name for the call's app, as older callers send it; read for one release, `accounts`
    # wins.
    account: str | None = Field(default=None, min_length=1, max_length=200)


class FenceIn(In):
    thread: str
    generation: int = Field(ge=1)


class FenceResult(Out):
    thread: str
    # The thread's fence after the raise: the generation sent.
    generation: int


class AbandonIn(In):
    key: str = Field(min_length=1, max_length=200)
    tool: str = Field(min_length=1, max_length=64)
    thread: str | None = None


class SignedInIn(In):
    # The key a refusal's connectedEvent named: `<connection id>:<person>`, or `<connection id>:team`.
    key: str = Field(min_length=3, max_length=300)
    # The refusal's `after`: only a sign-in at or after it counts.
    after: datetime


class WrittenTurnIds(Out):
    """The replies, of those asked about, that saved a document of the person asked for."""

    turn_ids: list[str]


class SignedInResult(Out):
    signed_in: bool


def _utc(t: datetime) -> datetime:
    """SQLite reads a zoned column back without its zone; every time stored here is UTC."""
    return t if t.tzinfo else t.replace(tzinfo=UTC)


class AbandonedCall(Out):
    id: str
    # ok, error, refused, running, replayed, in_progress or lost, as the log has it.
    outcome: str
    # The row carrying the write's side effect (its claim), as opposed to a refusal or a replay.
    effect: bool
    decision: str
    output: JsonValue = None
    error: dict[str, JsonValue] | None = None


class AbandonResult(Out):
    # True when the gateway had no call under the key and now refuses one; otherwise `call` is the one it has.
    abandoned: bool
    call: AbandonedCall | None


class CallContext(In):
    """What the calling service says about a call that the model's arguments cannot."""

    knowledge_bases: list[str] = Field(default_factory=list[str], alias="knowledgeBases", max_length=200)
    all_team_knowledge_bases: bool = Field(default=False, alias="allTeamKnowledgeBases")


class CallIn(In):
    tool: str
    input: dict[str, Any]
    key: str
    run_context: RunContext = Field(alias="runContext")
    approval_token: str | None = Field(default=None, alias="approvalToken")
    context: CallContext | None = None


class CodeCallIn(In):
    tool: str
    input: dict[str, Any] = Field(default_factory=dict[str, Any])


class GrantableOperation(Out):
    """A tool an agent may be granted: a published operation, with what a model needs to choose and call it."""

    name: str
    # What people see in place of the name (a plugin tool's manifest title); none for a tool without one.
    title: str | None = None
    description: str
    access: str
    input_schema: dict[str, JsonValue]
    requires_approval: bool
    # Who answers a call that waits, from the one resolver (`effective_answer`): "none", "person" (the asker confirms)
    # or "reviewer" (someone else with `reviewer_role`), and the level it came from.
    answer: str = "none"
    reviewer_role: str | None = None
    source: str = "team"
    approvers: int
    # Approving asks for a step-up: set on the operation, off by default.
    step_up: bool = False
    # The declared result shape (x-ops-shape), which agents-service's shaper prefers when the data fits it.
    output_shape: str | None = None
    module_id: str | None
    module_name: str
    # The caller's team has a test account of the app: a test run's write signs in there and changes nothing real, so
    # it never asks (gateway_calls holds no write on a test account either).
    test_account: bool = False
    # The class of data its module holds, which an agent's class is read from; none for a tool with no module.
    data_classification: DataClass | None = None
    # False for a tool the team turned off in its app's catalog: listed so a run can call it and be refused with the
    # fix (Turn on <tool>, or Ask an admin), never offered to agents to pick.
    added: bool = True


class SignedIn(Out):
    """Whose login of the app a call ran as: the team's or the person's own, the login's name and the account."""

    whose: Literal["team", "person"]
    login: str
    app: str


class CallResult(Out):
    call_id: str
    decision: str
    ok: bool
    output: JsonValue
    view: JsonValue = None
    replay_of: str | None = None
    signed_in: SignedIn | None = None


class ToolApproval(Out):
    approvers: int
    approver_team: str | None
    step_up: bool


class ToolUnavailable(Out):
    code: str
    message: str


class ToolAccess(Out):
    """A tool's access class, the one the policy decides on, and what a step reading it needs."""

    name: str
    access: str
    approval: ToolApproval
    # What the operation answers, a step's output fields before it runs; null when unknown.
    output_schema: dict[str, JsonValue] | None
    # How long the gateway may take over one call, which the engine's step waits out.
    deadline_seconds: float | None
    # Whether it only loads knowledge: nobody is offered it. A workflow step that names it runs; an agent whose skill
    # names it is not handed it.
    loads_knowledge: bool
    # Why the gateway refuses the team's calls of it as the team set its app up: the tool not added, the app off, the
    # tool hidden. None when a call goes on to its own checks, a missing sign-in among them.
    unavailable: ToolUnavailable | None


class Health(Out):
    """ok; or 503 degraded when the database is out of reach, or policy_drift when OPA holds another policy."""

    status: Literal["ok", "degraded", "policy_drift"]
    reason: Literal["database"] | None = None


def as_response(outcome: Outcome) -> JSONResponse:
    """POST /v1/calls' wire form of a call's outcome."""
    if isinstance(outcome, Refused):
        body = error_body(outcome.status, outcome.code, "; ".join(outcome.reasons))
        body["error"]["details"] = {"callId": outcome.call_id, "reasons": outcome.reasons, **outcome.details}
        return JSONResponse(body, status_code=outcome.status)
    return ok(call_answer(outcome))


def call_answer(outcome: Allowed) -> Json:
    """What a call that ran answers."""
    data: Json = {
        "callId": outcome.call_id,
        "decision": "allow",
        "ok": outcome.ok,
        "output": outcome.output,
        "view": outcome.view,
    }
    if outcome.replay_of:
        data["replayOf"] = outcome.replay_of
    if outcome.signed_in is not None:
        signed = outcome.signed_in
        data["signedIn"] = {"whose": signed["whose"], "login": signed["login"], "app": signed["app"]}
    return data


_TEAM_PATH = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MCP_OFF = "The MCP address is off for this install. Add mcp_gateway to OPS_FLAGS in the install config to turn it on."


async def _mcp_off(scope: Scope, receive: Receive, send: Send) -> None:
    """Every /mcp request while the mcp_gateway flag is off: a 404 that says why, not a bare not-found."""
    if scope["type"] == "http":
        await JSONResponse(error_body(404, "feature_off", MCP_OFF), status_code=404)(scope, receive, send)


log = get_logger("ops_tools.app")


async def _kept(start: Callable[[], Coroutine[Any, Any, None]]) -> None:
    """One process beside the server. Each reports its own failures on /health/background; one that still escapes is
    logged here, so it never cancels the TaskGroup, which would stop the server and the other processes with it."""
    try:
        await start()
    except Exception as e:
        log.warning("tools_background_stopped", error=f"{type(e).__name__}: {e}"[:500])


def create_gateway_app(
    *,
    opa: OpaClient,
    registry: ToolRegistry,
    log: CallLog,
    runner: ToolRunner,
    review_key: str,
    auth: Auth | None = None,
    rates: RateWindows | None = None,
    clock: Callable[[], float] = time.time,
    policy: str | None = None,
    routers: tuple[APIRouter, ...] = (),
    http_client: httpx.AsyncClient | None = None,
    egress: EgressPolicy | None = None,
    secret_resolver: SecretResolver | None = None,
    cors_origins: tuple[str, ...] = (),
    background: tuple[Callable[[], Coroutine[Any, Any, None]], ...] = (),
    write_approvals: WriteApprovals | None = None,
    own_requests: OwnRequests | None = None,
    send_check: SendCheck | None = None,
    authenticator: Authenticator | None = None,
    directory: Directory | None = None,
    code: CodeExecutor | None = None,
    plugins: PluginHost | None = None,
    cursor_key: bytes = b"",
    flags: Flags | None = None,
    modules: ModuleService | None = None,
    links: McpLinks | None = None,
    agents_url: str | None = None,
    approval_ttl_s: int | None = None,
    review_approvals: ReviewApprovals | None = None,  # who approved a call; without it no token is minted
) -> FastAPI:
    """`clock` is the time a token's expiry is judged by, sent to OPA with each call; tests pass a fixed one.
    `policy` is the Rego the gateway decides by, `policy/gateway.rego` unless given; it is written into OPA at start
    and checked there on every health probe. `routers` mounts the registry's routes (`ops_tools.modules`).
    `egress` is the policy every outbound request follows; without it no http operation runs. `http_client` is what
    those requests go through: by default the policy's own client, in tests one bound to a fake API.
    `secret_resolver` resolves `{{NAME}}` header references at call time; without it an operation needing a secret
    is refused. `cors_origins` are the browser origins (the console) allowed to call these routes. `auth` resolves
    callers (ops_identity's shared dependency); by default it is built from Settings for audience "tools". `background`
    runs beside the server from start-up and is cancelled at shutdown (the copy of reviews into Reviews).
    `write_approvals` reads each team's appChanges and appChangesByApp live; without it only a tool's own setting
    decides.
    `own_requests` asks platform-service live whether an asker holds Approvals decide; without it, the dev caller does.
    `authenticator` signs a module's calls in through its connection; without it a connection adds nothing.
    `directory` holds the teams the MCP adapter scopes each assistant's tools to; without it no /mcp.
    `flags` are the install's feature flags, none on unless given; /mcp needs `mcp_gateway` on.
    `agents_url` is where the MCP address's platform operations reach agents-service.
    `links` holds the teams' MCP links, each served at `/mcp/{team}/{link}`; without it only `/mcp/{team}` answers.
    `code` runs code operations on runner-service and checks their calls back; without it they fail.
    `review_key` signs approval tokens (POST /v1/approvals), which OPA verifies; `approval_ttl_s` is their life,
    Settings' review_token_ttl_seconds unless given."""
    rules = policy if policy is not None else POLICY_FILE.read_text()
    client = http_client or (egress_client(egress) if egress else httpx.AsyncClient())
    http_executor = HttpExecutor(client, egress, secret_resolver, authenticator)
    executor = Executor(
        runner,
        http_executor,
        mocks=MockAnswers(MockStore(log.engine)),
        code=code,
        # A plugin's Python tools run here, with the http executor's sign-in and egress client.
        plugins=PluginExecutor(plugins, http_executor, cursor_key) if plugins is not None else None,
    )
    expected = policy_hash(rules)
    counters = rates or RateWindows(log.engine)

    async def with_test_account(
        tenant_id: str, team_id: str | None, mods: dict[str, Module], rows: list[GrantableRow]
    ) -> set[str]:
        """The ids of the written-to modules whose app has a test account in `team_id`, as records.account_for
        chooses one for a test run: a plugin's app by its plugin, any other by its connection's app."""
        if not team_id:
            return set()
        store = ConnectionStore(log.engine)
        found: set[str] = set()
        with isolation.scope(tenant_id, team_id):
            for mid in {str(r.get("module_id") or "") for r in rows if r["access"] in WRITES} & set(mods):
                m = mods[mid]
                template = str(m.get("template_id") or "")
                conn = await store.get(tenant_id, str(m["connection_id"])) if m.get("connection_id") else None
                app = plugin_app(template.removeprefix("plugin:")) if template.startswith("plugin:") else None
                app = app or (conn.app_id if conn else None)
                if app and any(a.sandbox for a in await store.accounts(tenant_id, team_id, app)):
                    found.add(mid)
        return found

    access_check = Access()

    def approver(p: Principal) -> bool:
        return approves_own_writes(access_check, p)

    calls = GatewayCalls(
        registry=registry,
        log=log,
        opa=opa,
        executor=executor,
        counters=counters,
        send_check=send_check,
        clock=clock,
        approvals=write_approvals,
        approver=approver,
        # An approval the asker gave themselves counts only while they hold Approvals decide now.
        own_requests=own_requests,
        caller_rate_per_min=Settings().tools_rate_per_caller_per_min,
    )
    minter = ApprovalMint(
        calls,
        log,
        review_key,
        approval_ttl_s if approval_ttl_s is not None else Settings().review_token_ttl_seconds,
        clock=clock,
        reviews=review_approvals,
    )
    if modules is not None:
        # A tool page's Real run is this gateway's call, never a path of the registry's own.
        modules.real_runs = calls.console_run
        modules.approvals = calls.approvals
        if code is not None:
            modules.imports_check = code.check_imports

    resolved_auth = auth or Auth.from_settings(Settings(), audience="tools")
    mcp = (
        McpAdapter(
            calls=calls,
            registry=registry,
            directory=directory,
            auth=resolved_auth,
            public_url=Settings().tools_public_url,
            issuer_url=Settings().platform_public_url,
            links=links,
            agents_url=agents_url,
        )
        if directory is not None and (flags or Flags()).on("mcp_gateway")
        else None
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        await opa.load_review_key(review_key)
        await opa.load_identities(registered_identities())
        await opa.load_policy(rules)
        if await opa.loaded_policy_hash() != expected:
            raise PolicyMismatchError("OPA does not hold this gateway's policy after loading it; refusing to start.")
        # The supervisor every task a request starts runs on (background.start, such as the test after a sign-in), and
        # the processes beside the server as children of one TaskGroup: leaving it cancels each and waits for it, so
        # none outlives the server.
        async with background_supervisor(), asyncio.TaskGroup() as group:
            tasks = [group.create_task(_kept(job)) for job in background]
            try:
                async with mcp.running() if mcp is not None else nullcontext():
                    yield
            finally:
                for t in tasks:
                    t.cancel()

    app = FastAPI(title="Ops AI tool gateway", lifespan=lifespan, generate_unique_id_function=operation_id)
    install_error_handlers(app)
    install_held_hosts(app)
    install_auth(app, resolved_auth)
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(cors_origins),
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Content-Type", "Accept", "Authorization", "X-API-Key", "X-Team-Id"],
            max_age=600,
        )
    for router in routers:
        app.include_router(router)
    if mcp is not None:
        # A raw ASGI mount: the SDK writes its own responses, and MCP is not part of the REST OpenAPI.
        app.mount("/mcp", mcp)
    else:
        app.mount("/mcp", _mcp_off)

    if mcp is not None:

        @app.get("/.well-known/oauth-protected-resource/mcp/{team}", include_in_schema=False)
        @app.get("/.well-known/oauth-protected-resource/mcp/{team}/{link}", include_in_schema=False)
        async def mcp_resource_metadata(team: str, link: str | None = None) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
            """Tells an assistant that got a 401 at a team's MCP address, or one of its links, where to sign in (RFC
            9728): the address is the resource, on this service's own public base, and platform-service at its public
            base is its authorization server."""
            paths = [team] if link is None else [team, link]
            if mcp.public_url is None or mcp.issuer_url is None or not all(_TEAM_PATH.match(x) for x in paths):
                return JSONResponse(
                    error_body(503, "unavailable", "No sign-in issuer is set for this install."), status_code=503
                )
            return JSONResponse(
                {
                    "resource": f"{mcp.public_url}/mcp/{'/'.join(paths)}",
                    "authorization_servers": [mcp.issuer_url],
                    "bearer_methods_supported": ["header"],
                }
            )

    @app.get(
        "/health",
        tags=["gateway"],
        response_model=Health,
        response_model_exclude_none=True,
        responses={503: {"model": Health}},
    )
    async def health(response: Response) -> Health:  # pyright: ignore[reportUnusedFunction]
        """Off the request transaction: it asks the database and OPA whether they answer."""
        if not await reachable(log.engine):
            response.status_code = 503
            return Health(status="degraded", reason="database")
        # Another process writing a different policy into a shared OPA would change every decision; say so.
        if await opa.loaded_policy_hash() != expected:
            response.status_code = 503
            return Health(status="policy_drift")
        return Health(status="ok")

    @app.get("/health/background", name="background", tags=["health"], response_model=BackgroundHealthOut)
    async def health_background() -> dict[str, list[ProcessReport]]:  # pyright: ignore[reportUnusedFunction]
        """This service's background processes and their state; counts and error types only, no record's data."""
        return {"processes": background_report(await LOCAL_BEATS.read(), "tools", time.time())}

    def team_view(caller: Principal) -> Sees:
        """The modules a request of the caller's team may list, read and run: its own, workspace-level ones, and those
        approved for one of its workflows, a grant that covers the team's agents too. A token naming no team reaches
        only the modules with no team, so a request outside a team never lists, reads, runs or approves another
        team's module or grant."""
        if not caller.team_id:
            return lambda m, operation=None: m.get("team_id") is None
        team = (directory or Directory(teams=())).team(caller.team_id)
        return lambda m, operation=None: (directory or Directory(teams=())).sees_module(team, m, operation)

    @app.get(
        "/v1/grantable-operations",
        tags=["gateway"],
        response_model=Envelope[list[GrantableOperation]],
        responses=error_responses(),
    )
    async def grantable_operations(caller: CurrentService, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The operations an agent of the caller's tenant may be granted, for a service holding `tools:view`.
        agents-service lists, grants and hands a run its tools from here; it keeps no catalogue of its own. The team's
        write approval levels are asked of platform-service before the first read, so no connection is held while it
        answers."""
        can(caller, "tools", "view", what="the grantable operations")
        levels = await write_approvals.levels(caller.tenant_id, caller.team_id) if write_approvals else None
        rows: list[GrantableRow] = [{**r} for r in await registry.grantable(caller.tenant_id, team_view(caller))]
        if plugins is not None and caller.team_id:
            # A tool the team has not added from its app's catalog is listed as not added: agents are not offered it,
            # and a run that calls it is refused with the fix.
            off = await plugins.tools_off(caller.tenant_id, caller.team_id)
            rows = [{**r, "added": False} if str(r["name"]) in off else r for r in rows]
        mods = (
            {str(m["id"]): m for m in await registry.modules.all_teams(caller.tenant_id)}
            if registry.modules and any(r["module_id"] for r in rows)
            else {}
        )
        rows = [
            {**r, "data_classification": m["data_classification"]} if (m := mods.get(r["module_id"] or "")) else r
            for r in rows
        ]

        if write_approvals is not None:
            # The one rule behind the gateway's wait: each write's answer from its own setting, its app and the team.
            tested = await with_test_account(caller.tenant_id, caller.team_id, mods, rows)
            out: list[GrantableRow] = []
            for r in rows:
                if r["access"] not in WRITES:
                    out.append(r)
                    continue
                m = mods.get(str(r.get("module_id") or ""))
                ans = await write_approvals.answer(
                    caller.tenant_id,
                    caller.team_id,
                    m,
                    access=r["access"],
                    setting=r.get("setting"),
                    reviewer_role=r.get("setting_role"),
                    approvers=r["approvers"],
                    levels=levels,
                    test_account=str(r.get("module_id") or "") in tested,
                    tool=str(r["name"]),
                )
                out.append(
                    {
                        **r,
                        "requires_approval": ans["waits"],
                        "answer": ans["answer"],
                        "reviewer_role": ans["reviewerRole"],
                        "source": ans["source"],
                    }
                )
            rows = out
        if write_approvals is not None:
            tested = await with_test_account(caller.tenant_id, caller.team_id, mods, rows)
            rows = [{**r, "test_account": str(r.get("module_id") or "") in tested} for r in rows]
        data = [
            GrantableOperation.model_validate(
                {k: v for k, v in r.items() if k not in ("setting", "setting_role")}
            ).model_dump(by_alias=True)
            for r in rows
        ]
        return ok(data)

    @app.get("/v1/tools/{name}", tags=["gateway"], response_model=Envelope[ToolAccess], responses=error_responses())
    async def tool_access(name: str, caller: CurrentService, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Internal (service token): a tool's access class from the gateway's registry, the one the policy decides
        on. The review service asks here how many approvers a call needs instead of reading the registry itself. Read
        under `tools:view`, as the grantable operations are; a tool of another team answers 404."""
        can(caller, "tools", "view", what="the tool's access")
        access, policy, output, deadline, loading, resolved = await registry.described(
            name, caller.tenant_id, caller.team_id, team_view(caller)
        )
        if access == "unknown":
            return as_response(Refused("", 404, "not_found", [f"tool {name} is not registered with the gateway"]))
        approval = (
            ToolApproval(
                approvers=policy["approvers"], approver_team=policy["approver_team"], step_up=policy["step_up"]
            )
            if policy
            else ToolApproval(approvers=1, approver_team=None, step_up=False)
        )
        refused = team_refusal(resolved, loads_knowledge=loading)
        found = ToolAccess(
            name=name,
            access=access,
            approval=approval,
            output_schema=output,
            deadline_seconds=deadline,
            loads_knowledge=loading,
            unavailable=ToolUnavailable(code=refused[1], message=refused[2]) if refused else None,
        )
        return ok(found.model_dump(by_alias=True))

    @app.post("/v1/fences", tags=["gateway"], response_model=Envelope[FenceResult], responses=error_responses())
    async def raise_fence(body: FenceIn, caller: CurrentService, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Internal (service token): agents-service calls it when it takes a thread over, so the new generation is
        the fence before any write of the new owner, and a stalled old owner cannot write in between. Idempotent;
        a lower generation than the fence is refused with 409 `lease_superseded`, the fence's generation in the
        message."""
        can(caller, "tools", "view", what="a thread's write fence")
        current = await log.raise_fence(caller.tenant_id, body.thread, body.generation)
        if current > body.generation:
            return as_response(Refused("", 409, "lease_superseded", [f"fence is at generation {current}"]))
        return ok(FenceResult(thread=body.thread, generation=current).model_dump(by_alias=True))

    @app.post(
        "/v1/calls/abandon", tags=["gateway"], response_model=Envelope[AbandonResult], responses=error_responses()
    )
    async def abandon(body: AbandonIn, caller: CurrentService, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Internal (service token), for a workflow that lost the answer to a write: the call the gateway has under
        `key` (a claim still running past its expiry reads as lost), or, when it has none, the key abandoned so the
        call is refused if it arrives later (it was still in flight). One transaction under the key's lock, so a call
        and its abandon never both win. Idempotent."""
        can(caller, "tools", "view", what="a call's abandon")
        tenant = caller.tenant_id
        await log.expire_running(tenant_id=tenant, key=body.key)
        found = await log.abandon(tenant_id=tenant, key=body.key, tool=body.tool, thread_id=body.thread, sub=caller.sub)
        call = (
            AbandonedCall(
                id=found.id,
                outcome=found.outcome,
                effect=found.effect,
                decision=found.decision,
                output=found.output,
                error=found.error,
            )
            if found
            else None
        )
        return ok(AbandonResult(abandoned=found is None, call=call).model_dump(by_alias=True))

    @app.post(
        "/v1/sign-ins/check", tags=["gateway"], response_model=Envelope[SignedInResult], responses=error_responses()
    )
    async def signed_in(body: SignedInIn, caller: CurrentService, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Internal (service token), for a workflow step that parked on a sign-in: whether the account its refusal
        named holds a working sign-in made at or after that refusal. The connected event of a sign-in made between the
        refusal and the park finds no wait, so the worker asks once the wait is written (worker._signed_in_since)."""
        can(caller, "tools", "view", what="a sign-in's state")
        connection_id, person = connected_key_parts(body.key)
        token = await ConnectionStore(log.engine).token(caller.tenant_id, connection_id, person)
        fresh = token is not None and token.refused_at is None and _utc(token.refreshed_at) >= _utc(body.after)
        return ok(SignedInResult(signed_in=fresh).model_dump(by_alias=True))

    @app.get(
        "/v1/written-turns", tags=["gateway"], response_model=Envelope[WrittenTurnIds], responses=error_responses()
    )
    async def written_turns(  # pyright: ignore[reportUnusedFunction]
        caller: CurrentService,
        ids: Annotated[str, Query(min_length=1, max_length=20_000)],
        x_acting_for: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        """Internal (service token, `tools:view`): which of the replies `ids`, a comma-separated list, saved a
        document of the person the call acts for. agents-service asks before it replaces a reply, so an edit is not
        applied twice. Not a tool: no model calls it."""
        can(caller, "tools", "view", what="what a reply changed")
        if not x_acting_for:
            raise acting_for_refused("the call names no person")
        if caller.team_id is None:
            raise Forbidden("What a reply changed is read in a team.", code="team_required")
        acting = await resolved_auth.identity.acting_for(x_acting_for, caller)
        if not isinstance(runner, LocalToolRunner) or runner.file_tools is None:
            return ok(WrittenTurnIds(turn_ids=[]).model_dump(by_alias=True))
        asked = [i for i in dict.fromkeys(ids.split(",")) if i]
        person = principal_of(acting, caller.tenant_id)
        wrote = await runner.file_tools.written.wrote(asked, caller.tenant_id, caller.team_id, person)
        return ok(WrittenTurnIds(turn_ids=wrote).model_dump(by_alias=True))

    async def asked(body: CallIn, caller: Principal, acting_for: str | None) -> CallRequest:
        """The call a service sent. Whom it acts for comes only from the token platform-service signed for it."""
        acting = await resolved_auth.identity.acting_for(acting_for, caller) if acting_for else None
        return CallRequest(
            tool=body.tool,
            input=body.input,
            key=body.key,
            run_context=body.run_context.model_dump(),
            approval_token=body.approval_token,
            acting_for=acting,
            grant=KnowledgeGrant(tuple(body.context.knowledge_bases), body.context.all_team_knowledge_bases)
            if body.context
            else None,
        )

    @app.post("/v1/calls", tags=["gateway"], response_model=Envelope[CallResult], responses=error_responses())
    async def call(  # pyright: ignore[reportUnusedFunction]
        body: CallIn,
        caller: CurrentService,
        x_lease_generation: Annotated[int | None, Header()] = None,
        x_acting_for: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        """Off the request transaction: the gateway asks OPA, then runs the tool against its system, and records the
        call in short transactions of its own around that."""
        request = await asked(body, caller, x_acting_for)
        found = await calls.call(caller, request, generation=x_lease_generation, channel=API, sees=team_view(caller))
        return as_response(found)

    @app.post(
        "/v1/calls/stream",
        tags=["gateway"],
        response_model=Envelope[CallResult],
        responses={200: {"content": {ITEM_STREAM: {}}}, **error_responses()},
    )
    async def stream_call(  # pyright: ignore[reportUnusedFunction]
        body: CallIn,
        caller: CurrentService,
        x_acting_for: Annotated[str | None, Header()] = None,
    ) -> Response:
        """Internal (service token): POST /v1/calls for a source's fetch whose file is passed on as it arrives. Only a
        service that syncs sources (`knowledge:run`). A file comes as one line of JSON, the call's answer with the
        item's fields and its `size`, then that many bytes; an answer that ends sooner broke off. A fetch that carries
        no file apart, or fails, answers as POST /v1/calls does. Off the request transaction, as a call."""
        can(caller, "knowledge", "run", what="a source's file")
        request = await asked(body, caller, x_acting_for)
        carrier = Carrier()
        try:
            found = await calls.call(caller, request, channel=API, sees=team_view(caller), carrier=carrier)
            size = carrier.size_of(found.output) if isinstance(found, Allowed) else None
        except BaseException:
            await carrier.close()
            raise
        if size is None or isinstance(found, Refused):
            await carrier.close()
            return as_response(found)
        return ItemStream(call_answer(found), carrier, size)

    @app.post("/v1/calls/decide", tags=["gateway"], response_model=Envelope[DecideResult], responses=error_responses())
    async def decide(  # pyright: ignore[reportUnusedFunction]
        body: CallIn,
        caller: CurrentService,
        x_acting_for: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        """Internal (service token): what POST /v1/calls would do with this call, from the same checks, with nothing
        sent, claimed or logged. The kernel asks it before a tool runs, so a write that waits for a person pauses
        there. Only a service holding tools:approve (403 scope_required). Off the request transaction, as a call."""
        require_approve_scope(caller)
        acting = await resolved_auth.identity.acting_for(x_acting_for, caller) if x_acting_for else None
        request = CallRequest(
            tool=body.tool,
            input=body.input,
            key=body.key,
            run_context=body.run_context.model_dump(),
            approval_token=body.approval_token,
            acting_for=acting,
        )
        found = await calls.call(caller, request, channel=API, sees=team_view(caller), decide_only=True)
        return ok(decide_result(found, input_hash(body.input)).model_dump(by_alias=True))

    @app.post("/v1/approvals", tags=["gateway"], response_model=Envelope[ApprovalToken], responses=error_responses())
    async def approvals(  # pyright: ignore[reportUnusedFunction]
        body: ApprovalIn,
        caller: CurrentService,
        x_acting_for: Annotated[str | None, Header()] = None,
    ) -> JSONResponse:
        """Internal (service token): the approval token for one call its approvers decided. The call is decided again,
        the person it acts for (X-Acting-For) counts as an approver only while the tenant's approval policy lets an
        asker decide (403 own_request), and a step that already sent another write is closed (409
        interrupt_closed). Only a service holding tools:approve (403 scope_required). X-Acting-For is required (403
        asker_required): a person's token, or `no-person` for a thread agents-service records no person for. Every
        approver must have a recorded approval of this input (409 approver_not_recorded). The token is never stored.
        Off the request transaction, as a call."""
        require_approve_scope(caller)
        # The no-person marker is read here alone: on /v1/calls and /v1/calls/decide it is no token and is refused.
        no_person = x_acting_for == ACTING_FOR_NO_PERSON
        named = x_acting_for if x_acting_for and not no_person else None
        acting = await resolved_auth.identity.acting_for(named, caller) if named else None
        minted = await minter.mint(caller, body, acting, no_person=no_person, sees=team_view(caller))
        return ok(minted.model_dump(by_alias=True))

    @app.post("/v1/code-runs/calls", tags=["gateway"], response_model=Envelope[CallResult], responses=error_responses())
    async def code_run_call(  # pyright: ignore[reportUnusedFunction]
        body: CodeCallIn, caller: CurrentService, x_code_run: Annotated[str | None, Header()] = None
    ) -> JSONResponse:
        """Internal: one `ops.call` from a running code operation, sent by runner-service with the run's call
        token. Only a tool the operation binds is called, decided as the run's caller's own gateway call. Off the
        request transaction, as a gateway call."""
        can(caller, "tools", "run", what="a code run's calls")
        if code is None:
            raise Unprocessable("This gateway runs no code.", code="runner_unavailable")
        claims = run_claims(x_code_run, code.signer)
        if body.tool not in claims.get("bindings", []):
            message = f"{body.tool} is not one of the tools this function may call."
            raise Unprocessable(message, code="binding_forbidden")
        principal = run_caller(claims)
        request = CallRequest(
            tool=body.tool,
            input=body.input,
            # The same call with the same input in one run is the same call: a write is claimed once.
            key=f"{claims['key']}:{body.tool}:{input_hash(body.input)[:16]}",
            run_context={"act": f"code:{claims['operation']}", "environment": claims.get("environment")},
            acting_for=run_acting_for(claims),
            grant=run_grant(claims),
            reader=run_reader(claims),
        )

        async def prepare(resolved: Resolved | None, args: Json) -> tuple[Json, list[str]]:
            return await resolve_handles(claims, resolved, args, secret_resolver)

        found = await calls.call(
            principal,
            request,
            channel=API,
            prepare=prepare,
            sees=team_view(principal),
        )
        return as_response(found)

    return app
