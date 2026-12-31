"""The one call path: every tool call, whichever route took it, is decided and run here. POST /v1/calls and the
MCP adapter build a `CallRequest`, call `GatewayCalls.call` with the verified caller, and map the outcome to their own
wire form, so a call over MCP meets every rule a REST call meets: the registry decides the access class, the schema and
limits hold, check before sending judges a write with no approval, OPA checks the approval token, writes are claimed
once, the per-operation rate is spent, the executor runs on the egress policy, and the call log keeps the row.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, NotRequired, TypedDict, cast

from ops_access import Access
from ops_agent_kernel.ports import ToolOutcome
from ops_identity import ActingForPerson, Principal
from ops_policy import input_hash
from ops_service_kit.errors import ApiError, Forbidden, ServiceUnavailable
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.logging import get_logger

from .auth import SIGNED_AS, SIGNED_WITH, Authenticator, SignedAs
from .environments import TEST
from .executor import ConsoleRan, ConsoleRefused, Executor, Trial, invalid_fields
from .knowledge_tools import KnowledgeGrant
from .limits import amount_refusal
from .modules.directory import Sees
from .modules.policy import OwnRequests, WriteApprovals
from .modules.review_events import SYSTEM_TOOLS
from .opa import OpaClient
from .plugins.carrier import Carrier
from .registry import Resolved, ToolRegistry
from .secrets import scrub
from .send_check import NEEDS_REVIEW, SendCheck
from .store import CallAbandonedError, CallLog, LeaseSupersededError
from .store.modules import Module, Operation
from .store.rate_windows import RateWindows
from .tokens import claims_of
from .tools import ToolCaller

log = get_logger("ops_tools.gateway_calls")

API, MCP = "api", "mcp"
# A person's Real run from a tool page: the same checks as any call, logged under that person.
CONSOLE = "console"
# A write refused because the team's approval rules (appChanges, appChangesByApp) could not be read.
RULES_UNAVAILABLE = "approval_rules_unavailable"
# A call refused because the policy engine could not be asked: nothing was decided against it, so it may be sent again.
ENGINE_UNAVAILABLE = "policy_engine_unavailable"

# Turns a call's input into what is sent, and names the values to scrub from its answer (code runs).
Prepare = Callable[[Resolved | None, Json], Awaitable[tuple[Json, list[str]]]]
# Runs an operation its route owns (the MCP address's platform operations, mcp_tools.py) in place of the executor.
Run = Callable[[Json], Awaitable[ToolOutcome]]


@dataclass(frozen=True)
class CallRequest:
    tool: str
    input: Json
    key: str
    # thread, step, act and environment, as POST /v1/calls' runContext carries them.
    run_context: Json = field(default_factory=Json)
    approval_token: str | None = None
    # The person the call acts for, from a verified acting-for token; never from `run_context`.
    acting_for: ActingForPerson | None = None
    # The knowledge bases the caller was given, from its service or its MCP link; never from `input`.
    grant: KnowledgeGrant | None = None
    # Whose rights the call opens knowledge files with, from a code run's signed token; None for any other call,
    # which is the person it acts for or its own caller.
    reader: Principal | None = None
    # The person's own yes to a test run that asks them first, from the console's approval card. Honoured only on the
    # console channel, only for the answer "ask the person", and only for the person the call acts for.
    confirmed: bool = False


class CallLogRow(TypedDict):
    """The call row `call` builds and passes to the log as keyword arguments (`GatewayCalls.record`, `claim`). The run
    context's thread, step and act are what the caller sent; the rest is the gateway's own."""

    id: str
    tenant_id: str
    team_id: str | None
    tool: str
    access: str
    input_hash: str
    idempotency_key: str
    thread_id: JsonValue
    step: JsonValue
    sub: str
    act: JsonValue
    approvers: list[str]
    created_at: str
    module_id: str | None
    approval_token_id: str | None
    environment: str
    connection_id: str | None
    channel: str
    client_name: str | None
    client_id: str | None
    link_id: str | None
    caller_name: str | None
    acting_for: str | None
    decision: NotRequired[str]
    reasons: NotRequired[list[str]]
    credential: NotRequired[str | None]
    signed_in_as: NotRequired[str | None]


@dataclass(frozen=True)
class Decided:
    """What a call that passed every check up to its claim is bound to: the input hash an approval names, and how
    many distinct people the token must name."""

    input_hash: str
    approvers_needed: int
    # It waits for a person: OPA asks a token of it, or the check before sending held it. `reason` says why.
    needs_review: bool = False
    reason: str = ""
    # The team asks the person the call acts for to confirm it, so their own yes is the approval.
    asker_confirms: bool = False


@dataclass(frozen=True)
class Allowed:
    call_id: str
    ok: bool
    output: Any
    view: Any = None
    replay_of: str | None = None
    # Whose login of the app the call ran as (the team's or the person's), for the chat's card; None with no account.
    signed_in: SignedAs | None = None
    # A write asked for as a plan only (`call(plan_only=True)`): what it would send, and nothing was sent or logged.
    planned: Json | None = None
    # A call asked for as a decision only (`call(decide_only=True)`): it would run as asked; nothing was sent or logged.
    decided: Decided | None = None


@dataclass(frozen=True)
class Refused:
    call_id: str
    status: int
    code: str
    reasons: list[str]
    # What the refusal adds for the caller: the rate limit and its reset, or the fields that failed the schema.
    details: Json = field(default_factory=Json)


Outcome = Allowed | Refused


def _token_ref(token: str | None) -> str | None:
    """What the call log keeps of an approval token: a fingerprint that identifies it and cannot be replayed."""
    return "apt:" + hashlib.sha256(token.encode()).hexdigest()[:32] if token else None


# The refusal for a call acting for a person who has not connected their own account, made before the request is
# built (auth.Authenticator._not_linked).
NOT_LINKED = "CONNECTION_NOT_LINKED"


def _error_of(outcome: ToolOutcome) -> Json | None:
    """The executor's {code, message} on a failed call, for the call log."""
    output: Any = outcome.output
    if outcome.ok or not isinstance(output, dict):
        return None
    error: Any = cast(Json, output).get("error")
    return cast(Json, error) if isinstance(error, dict) else None


def system_call(token: str | None, workflow: str) -> bool:
    """Whether a verified approval token was minted for a run of `workflow` while it is a system workflow."""
    try:
        claims = claims_of(token) if token else {}
    except (IndexError, ValueError):
        return False
    return claims.get("system") is True and claims.get("workflow") == workflow


def _approvers(token: str | None) -> list[str]:
    try:
        return list(claims_of(token).get("approvers", [])) if token else []
    except (IndexError, ValueError):
        return []


WRITES = {"write"}
# OPA's reason for a write that carries no token (policy/gateway.rego): a decision answers it as needs_review.
TOKEN_ASKED = {"write needs an approval token"}
# Decides whether an approval the asker gave themselves still counts (asker_refusal).
ACCESS = Access()


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def chosen_accounts(value: object) -> dict[str, str]:
    """The run context's `accounts`, app id to account name, keeping only text entries: what a step, an agent or a
    chat chose for each app. The registry reads the entry for the call's own app (PluginHost.for_call)."""
    if not isinstance(value, dict):
        return {}
    given = cast(dict[object, object], value)
    return {k: v.strip() for k, v in given.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}


# The services that read knowledge sources, as their signed tokens name them: kb-service for a sync, a preview and a
# source's picker, files-service for a watched folder. Agents and workflows call as service:agents.
SOURCE_READERS = frozenset({"service:kb", "service:files"})


# A refusal as the gateway answers it: status, code, reason and what it adds for the caller.
Refusal = tuple[int, str, str, dict[str, Any]]


def _not_added(module: Module, op: Operation, *, loads_knowledge: bool) -> Refusal | None:
    """The team has not added the tool from its app's catalog."""
    # A tool the team's plugin version lacks is refused as that (`_hidden`, naming the update): adding it from the
    # catalog cannot help until the team takes the update.
    version_hidden = not op["enabled"] and bool(op.get("hidden_reason"))
    tools_on = module.get("tools_on")
    if tools_on is None or op["name"] in tools_on or version_hidden:
        return None
    app = str(module.get("app_title") or module["display_name"])
    title = str(module.get("tool_titles", {}).get(op["name"]) or op["name"])
    who = "someone who manages the team's apps"
    # What the chat's card offers in place: Turn on <tool> on the app's Tools tab, or Ask an admin.
    template = str(module.get("template_id") or "")
    app_id = template if template.startswith("plugin:") else f"module:{module['id']}"
    said = f"{app}'s {title} is not added to this team; {who} adds it "
    if loads_knowledge:
        # The app's page lists tools for agents only, so the command line is where this one is added.
        said += f"with `opsai apps add-tool {app_id} {op['name']}`. {app}'s page does not list it: it loads knowledge."
    else:
        said += f"from {app}'s Tools tab."
    return 403, "TOOL_NOT_ADDED", said, {"app": app, "appId": app_id, "tool": op["name"], "toolTitle": title}


def _app_off(module: Module, *, account_known: bool) -> Refusal | None:
    """The app is off for the caller's team, or the install does not load it: refused before approval, so no write waits
    for a person. Off for the team names the app and team as CONNECTION_NOT_LINKED names its account, so the caller can
    show who turns it on. `account_known`: the call's account is settled, so a setting of its own that no header can
    carry refuses the call too; another account may be fine."""
    if off := module.get("app_off"):
        return 403, "APP_OFF_FOR_TEAM", str(module.get("plugin_off")), dict(off)
    if why := module.get("plugin_off") or (module.get("header_unsendable") if account_known else None):
        return 403, "PLUGIN_DISABLED", str(why), {}
    return None


def _hidden(module: Module, op: Operation) -> Refusal | None:
    """The operation is hidden, its module is not published, or the module drifted from what was reviewed."""
    if not op["enabled"]:
        why = op.get("hidden_reason") or f"{op['name']} is hidden in {module['display_name']}"
        return 403, "operation_hidden", str(why), {}
    if module["status"] != "published":
        return 403, "module_not_published", f"{module['display_name']} is not published", {}
    if module["drift"]:
        # The server's tools no longer match what was reviewed; nothing runs until the module is reviewed again.
        return 403, "module_drifted", f"{module['display_name']} has drifted from its reviewed tool list", {}
    return None


def team_refusal(resolved: Resolved | None, *, loads_knowledge: bool) -> Refusal | None:
    """Why every call of the tool is refused as the team set its app up, or None: what `GET /v1/tools/{name}` says
    before a call is made. What only the account decides (a sign-in that is missing, a setting of its own) is not one: a
    call may name another account."""
    if resolved is None or resolved.module is None or resolved.operation is None:
        return None
    module, op = resolved.module, resolved.operation
    return (
        _not_added(module, op, loads_knowledge=loads_knowledge)
        or _app_off(module, account_known=False)
        or _hidden(module, op)
    )


def _before_policy(
    resolved: Resolved | None, args: Json, *, loads_knowledge: bool = False, reads_sources: bool = False
) -> Refusal | None:
    """Registry checks that need no decision from OPA: a hidden operation, an unpublished or drifted module, or input
    that fails the operation's schema, or an amount over its limit, is refused before the policy is asked and before
    anything leaves the gateway. `loads_knowledge`: the tool only loads knowledge; `reads_sources`: a service that reads
    sources calls it, and then it runs while its app is on."""
    if resolved is None or resolved.operation is None or resolved.module is None:
        return None
    op, module = resolved.operation, resolved.module
    # Refused before any sign-in is asked for. A service that reads sources needs no adding: the app's page has none.
    reads = loads_knowledge and reads_sources
    if not reads and (refusal := _not_added(module, op, loads_knowledge=loads_knowledge)):
        return refusal
    if module.get("sign_in_needed"):
        # Each person signs in, and the account has no instance yet: the plugin is on. Refused as a
        # missing sign-in, not as the plugin being off, so the tool page does not say the team admin must sign in.
        return 403, "CONNECTION_NOT_LINKED", str(module.get("sign_in_needed")), {}
    if module.get("instance_missing"):
        # The team account has not signed in yet. The plugin is on.
        return 403, "NOT_SIGNED_IN", str(module.get("instance_missing")), dict(module.get("team_sign_in") or {})
    if refusal := _app_off(module, account_known=True):
        return refusal
    if choice := module.get("account_choice"):
        # The person holds two accounts of the app and chose no default: refused before any sign-in is used, naming the
        # accounts, so chat asks which and the person may save it as their default.
        said = f"You have {len(choice['accounts'])} {choice['app']} accounts connected; choose which this uses."
        return 403, "ACCOUNT_CHOICE_NEEDED", said, dict(choice)
    if module.get("account_missing"):
        # The account a call named is not one of the team's accounts of the app: refused, never defaulted.
        return 404, "ACCOUNT_NOT_FOUND", str(module.get("account_missing")), {}
    if module.get("account_not_yours"):
        # One person's own account, named by a call that does not act for them (a step, a schedule, someone else).
        return 403, "ACCOUNT_NOT_YOURS", str(module.get("account_not_yours")), {}
    if module.get("sandbox_required"):
        # A test run named a live account and the app has no test account to use in its place.
        return 409, "SANDBOX_REQUIRED", str(module.get("sandbox_required")), {}
    if module.get("package_missing"):
        # A package app on an account whose last Test found the package's objects missing: refused before the call
        # reaches the system, which would answer with an error naming an object nobody chose.
        return 409, "PACKAGE_MISSING", str(module.get("package_missing")), {}
    if refusal := _hidden(module, op):
        return refusal
    problems = invalid_fields(op["input"], args)
    if problems:
        fields = ", ".join(f"{p['field']} ({p['message']})" for p in problems)
        return (
            422,
            "invalid_input",
            f"input does not match {op['name']}'s schema: {fields}",
            {"invalid": problems},
        )
    # The amount limit holds before the policy and before any request is built (shared with the test panel).
    if (over := amount_refusal(op, args)) is not None:
        return over.status, over.code, over.message, {}
    return None


async def sign_in_details(
    auth: Authenticator | None,
    tenant_id: str,
    module: Module | None,
    person: ActingForPerson | None,
    access: str,
) -> Json:
    """A person's missing sign-in refused before the sign-in step names the account, its app and a link, as the one
    the sign-in step refuses does, so chat draws its Connect card; without them the chat showed a bare error."""
    connection_id = module.get("connection_id") if module else None
    details: Json = {"reason": "not_connected", "access": "write" if access == "write" else "read"}
    if module and module.get("display_name"):
        details["app"] = str(module.get("app_title") or module["display_name"])
    if auth is not None and person is not None and connection_id:
        details |= await auth.sign_in_request(tenant_id, str(connection_id), person)
    return details


def caller_window(caller: Principal, acting_for: ActingForPerson | None, rate_key: str) -> str | None:
    """The rate window of one caller's calls to one operation: the person a run acts for, the person, or the API key
    calling. None for a service acting for nobody, which the operation's limit alone holds. The key is hashed to a
    fixed length that fits the window's operation column, under a prefix no operation name takes."""
    if acting_for is not None:
        who = f"person:{acting_for.sub}"
    elif caller.kind == "person":
        who = f"person:{caller.sub}"
    elif caller.kind == "api_key":
        who = f"key:{caller.key_id or caller.sub}"
    else:
        return None
    return "caller:" + hashlib.sha256(f"{who}\x00{rate_key}".encode()).hexdigest()


class RunWith(TypedDict, total=False):
    """What only some calls hand the executor: a tool page's Real run, or a source sync's fetch."""

    trial: Trial | None
    secret_values: dict[str, str] | None
    carrier: Carrier


class GatewayCalls:
    def __init__(
        self,
        *,
        registry: ToolRegistry,
        log: CallLog,
        opa: OpaClient,
        executor: Executor,
        counters: RateWindows,
        send_check: SendCheck | None,
        clock: Callable[[], float] = time.time,
        approvals: WriteApprovals | None = None,
        approver: Callable[[Principal], bool] | None = None,
        own_requests: OwnRequests | None = None,
        caller_rate_per_min: int = 30,
    ) -> None:
        self.registry = registry
        # Calls one person or API key may make to one operation in a minute (Settings.tools_rate_per_caller_per_min).
        self.caller_rate_per_min = caller_rate_per_min
        # Whether a write's asker may approve it themselves, read live from platform-service at each call.
        self.own_requests = own_requests or OwnRequests(None)
        self.log = log
        self.opa = opa
        self.executor = executor
        self.counters = counters
        self.send_check = send_check
        # The team's and apps' approval settings; without them only the tool's own setting and MCP decide.
        self.approvals = approvals or WriteApprovals()
        # Whether the caller holds the approver role in the team (can() over the roles grid); nobody without it.
        self.approver = approver
        self.clock = clock

    async def _run(self, resolved: Resolved, tool: str, args: Json, own: Run | None = None, **kw: Any) -> ToolOutcome:
        """The executor's outcome, or a failed one when it raises. A write's row was claimed as running, and a row left
        running answers every retry "already running", so the run's step could neither finish nor fail."""
        try:
            return await own(args) if own is not None else await self.executor.run(resolved, tool, args, **kw)
        except Exception as e:
            # The exception's text can carry a filled request or a secret, so only its class is kept.
            log.exception("gateway_call_failed", tool=tool, error=type(e).__name__)
            return ToolOutcome(False, {"error": {"code": "CALL_FAILED", "message": f"{tool} failed before an answer."}})

    async def console_run(
        self,
        caller: Principal,
        *,
        tool: str,
        args: Json,
        environment: str,
        act: str,
        trial: Trial,
        secret_values: dict[str, str] | None,
        confirmed: bool = False,
        plan_only: bool = False,
        key: str | None = None,
        accounts: dict[str, str] | None = None,
    ) -> ConsoleRan | ConsoleRefused:
        """A tool page's Real run as one gateway call, so it meets every rule an agent's call meets: approvals,
        limits, the egress policy, the team's account and the call log. The answer is plain data, so the module
        service needs no gateway types: {callId, ok, output} when it ran, {callId, status, code, reasons} when not.
        With `plan_only` a write comes back as {callId, ok, output: None, planned} and is not sent; `key` sends a
        confirmed plan under the plan's own key, so a second confirm replays the first instead of sending again."""
        # The person who pressed Run is whom the call acts for: their own sign-in signs it on an app each person
        # signs in to, and Usage names them.
        person = (
            ActingForPerson(sub=caller.sub, email=caller.email, name=caller.name, team_id=caller.team_id)
            if caller.kind == "person" and caller.team_id
            else None
        )
        req = CallRequest(
            tool=tool,
            input=args,
            key=key or new_id("console"),
            run_context=cast(
                Json,
                {
                    "environment": environment,
                    "act": act,
                    # A confirmed plan's key is its step too: the one-write index holds on the step, and a step left
                    # empty never conflicts, so a second confirm would send again.
                    **({"step": key} if key else {}),
                    **({"accounts": accounts} if accounts else {}),
                },
            ),
            acting_for=person,
            confirmed=confirmed,
        )
        out = await self.call(
            caller, req, channel=CONSOLE, trial=trial, secret_values=secret_values, plan_only=plan_only
        )
        if isinstance(out, Refused):
            return {"callId": out.call_id, "status": out.status, "code": out.code, "reasons": out.reasons}
        ran: ConsoleRan = {"callId": out.call_id, "ok": out.ok, "output": out.output}
        if out.planned is not None:
            ran["planned"] = out.planned
        if out.replay_of:
            ran["replayOf"] = out.replay_of
        return ran

    async def _asker_refusal(self, tenant_id: str, req: CallRequest) -> Forbidden | None:
        """403 `own_request` when the call's approval names the person it acts for and they may not decide their own
        request in their team now; the token alone cannot say, since the cell may have been unticked after it was
        minted."""
        if req.acting_for is None:
            return None
        approvers = _approvers(req.approval_token)
        return await self.own_requests.refusal(
            tenant_id, req.acting_for.team_id, req.acting_for.email, approvers, what="this write"
        )

    async def call(
        self,
        caller: Principal,
        req: CallRequest,
        *,
        generation: int | None = None,
        channel: str = API,
        client_name: str | None = None,
        prepare: Prepare | None = None,
        sees: Sees | None = None,
        trial: Trial | None = None,
        secret_values: dict[str, str] | None = None,
        operation: tuple[Resolved, Run] | None = None,
        link_id: str | None = None,
        plan_only: bool = False,
        decide_only: bool = False,
        carrier: Carrier | None = None,
    ) -> Outcome:
        """One call for `caller`, the verified principal of whichever route took it. `generation` is a run's lease
        generation (writes are fenced on it); `channel` and `client_name` say where the call came from, for the log.
        `sees` is the caller's team's view of the modules: an operation of a module outside it is refused. A tool page's
        Real run passes `trial`, which records the request as sent with its secrets hidden, and `secret_values`, values
        typed for this one call in place of unset secrets (never stored or logged). `operation` is an operation the
        route owns and no registry module holds, with how it runs: it meets the same log, approval and rate checks.
        `plan_only` is the one dry-run seam: a write that passes the team, input and limit checks comes back as
        `Allowed.planned`, what it would send, before any approval, claim, rate spend, sign-in or executor runs, and
        no row is logged; a read is not affected and runs. `decide_only` runs every check up to the claim and answers
        `Allowed.decided` when the call would run: nothing is logged, claimed, spent or sent (POST /v1/calls/decide).
        `carrier` takes the file a source's fetch leaves unread (POST /v1/calls/stream)."""
        call_id = new_id("gwc")
        shown: RunWith = {"trial": trial, "secret_values": secret_values} if trial is not None else {}
        if carrier is not None:
            shown["carrier"] = carrier
        started = time.monotonic()

        def elapsed() -> int:
            return round((time.monotonic() - started) * 1000)

        async def record(**kw: Any) -> None:
            # A decision is asked before the call is made, so a refusal it finds is the caller's to act on, not a row.
            if not decide_only:
                await self.log.record(**kw)

        # The run the call is made in, live (production) or test; the registry picks the account it signs in with
        # from it (connections.records.account_for).
        run = str(req.run_context.get("environment") or TEST)
        own = operation[1] if operation is not None else None
        resolved = (
            operation[0]
            if operation is not None
            else await self.registry.resolve(
                req.tool,
                tenant_id=caller.tenant_id,
                team_id=caller.team_id,
                run=run,
                account=_text(req.run_context.get("account")),
                accounts=chosen_accounts(req.run_context.get("accounts")),
                person=req.acting_for.sub if req.acting_for else None,
            )
        )
        access = resolved.access if resolved else "unknown"
        digest = input_hash(req.input)
        ctx = req.run_context
        row: CallLogRow = {
            "id": call_id,
            "tenant_id": caller.tenant_id,
            # The team the call acts in, so Usage shows a team only its own calls, also on a module every team shares;
            # a caller with no team (a service acting for the tenant) leaves the module's own team.
            "team_id": caller.team_id or (resolved.module.get("team_id") if resolved and resolved.module else None),
            "tool": req.tool,
            "access": access,
            "input_hash": digest,
            "idempotency_key": req.key,
            "thread_id": ctx.get("thread"),
            "step": ctx.get("step"),
            "sub": caller.sub,
            "act": ctx.get("act"),
            "approvers": _approvers(req.approval_token),
            "created_at": now_iso(),
            "module_id": resolved.module["id"] if resolved and resolved.module else None,
            "approval_token_id": _token_ref(req.approval_token),
            # The run the call was made in; connection_id names the account it signed in with.
            "environment": run,
            "connection_id": resolved.module.get("connection_id") if resolved and resolved.module else None,
            "channel": channel,
            "client_name": client_name,
            "client_id": caller.client_id,
            # The MCP link the call came through, so the link's page lists its own calls.
            "link_id": link_id,
            "caller_name": (caller.name or caller.email or None) if caller.kind in ("person", "api_key") else None,
            "acting_for": req.acting_for.email if req.acting_for else None,
        }

        async def over_rate() -> Refused | None:
            """Spends one of the caller's own calls to the operation this minute, then one of the operation's; past
            either limit the call is refused and logged. The caller's count is spent first, so a caller held at its
            own limit spends none of the count everyone shares. Only a call that passed every other check and is
            about to run spends one."""
            if resolved is None or resolved.operation is None:
                return None
            op = resolved.operation
            rate_key = str(op.get("rate_key") or op["name"])
            limit = int(op["rate_limit_per_min"])
            whose = caller_window(caller, req.acting_for, rate_key)
            own = False
            if (
                whose is not None
                and not (spent := await self.counters.spend(caller.tenant_id, whose, self.caller_rate_per_min)).allowed
            ):
                limit, own = self.caller_rate_per_min, True
            else:
                spent = await self.counters.spend(caller.tenant_id, rate_key, limit)
            if spent.allowed:
                return None
            whose_limit = "the caller's own rate limit" if own else "rate limit"
            reason = f"{whose_limit} of {limit} calls a minute reached for {op['name']}"
            row.update(decision="deny", reasons=[reason])
            error = {"code": "RATE_LIMITED", "message": reason}
            if access in WRITES:
                await self.log.refuse_claimed(call_id, reasons=[reason], error=error, latency_ms=elapsed())
            else:
                await self.log.record(**row, outcome="refused", latency_ms=elapsed(), error=error)
            return Refused(call_id, 429, "RATE_LIMITED", [reason], {"limit": limit, "resetAt": spent.reset_at})

        named = str(resolved.operation["name"]) if resolved is not None and resolved.operation is not None else None
        if (
            sees is not None
            and resolved is not None
            and resolved.module is not None
            and not sees(resolved.module, named)
        ):
            reason = f"{req.tool} belongs to a module outside this team"
            row.update(decision="deny", reasons=[reason])
            await record(
                **row, outcome="refused", latency_ms=elapsed(), error={"code": "team_forbidden", "message": reason}
            )
            return Refused(call_id, 403, "team_forbidden", [reason])
        args, hide = req.input, list[str]()
        if prepare is not None:
            # A code run's call: its secret handles become values here, after the input hash was taken, so
            # neither the hash nor the log row holds a value, and the answer is scrubbed of them.
            try:
                args, hide = await prepare(resolved, req.input)
            except ApiError as e:
                row.update(decision="deny", reasons=[e.message])
                error = {"code": e.code, "message": e.message}
                await record(**row, outcome="refused", latency_ms=elapsed(), error=error)
                return Refused(call_id, e.status, e.code, [e.message])
        early = _before_policy(
            resolved,
            args,
            loads_knowledge=self.registry.loads_knowledge(resolved),
            reads_sources=caller.kind == "service" and caller.sub in SOURCE_READERS,
        )
        if early is not None:
            status, code, reason, details = early
            if code == NOT_LINKED:
                module = resolved.module if resolved else None
                details = await sign_in_details(
                    self.executor.http.auth, caller.tenant_id, module, req.acting_for, access
                )
            row.update(decision="deny", reasons=[reason])
            await record(**row, outcome="refused", latency_ms=elapsed(), error={"code": code, "message": reason})
            return Refused(call_id, status, code, [reason], details)
        if plan_only and access in WRITES:
            plan = await self.executor.plan(resolved or Resolved(access, "local"), req.tool, args)
            return Allowed(call_id, True, None, planned=plan)
        policy = await self.registry.policy_for(req.tool, caller.tenant_id, caller.team_id) if resolved else None
        # From the registry and the team's settings, never the caller: whether this write needs an approval token.
        # `effective_answer` is the one rule: the tool's own setting, then its app's, then the team's; MCP always waits.
        module = resolved.module if resolved else None
        # A write signed in with the app's test account changes nothing real; the team's checkbox decides if it asks.
        on_test_account = bool((module or {}).get("sandbox"))
        needs = False
        # An answer of "person" is the asker's own confirmation in chat, so the four-eyes check below does not apply.
        confirmed_by_asker = False
        if access in WRITES:
            levels = await self.approvals.levels(caller.tenant_id, caller.team_id)
            if levels[0] is None:
                # Whether this write needs an approval cannot be known, so it never runs; reads are unaffected.
                reason = "The team's approval rules could not be read, so this write was not run. Try again shortly."
                row.update(decision="deny", reasons=[reason])
                await record(
                    **row, outcome="refused", latency_ms=elapsed(), error={"code": RULES_UNAVAILABLE, "message": reason}
                )
                return Refused(call_id, 503, RULES_UNAVAILABLE, [reason])
            setting, setting_role = await self.registry.approval_setting(req.tool, caller.tenant_id, caller.team_id)
            answer = await self.approvals.answer(
                caller.tenant_id,
                caller.team_id,
                module,
                levels=levels,
                access=access,
                setting=setting,
                reviewer_role=setting_role,
                approvers=(policy["approvers"] if policy else 0) or 1,
                channel=(
                    "mcp"
                    if channel == MCP
                    else "test"
                    if channel == CONSOLE and run == TEST
                    # Nobody in a chat to confirm (a workflow, a schedule): "ask the person" goes to the reviewer role.
                    else "workflow"
                    if req.acting_for is None
                    else "chat"
                ),
                test_account=on_test_account,
                tool=req.tool,
                # Only a route-owned operation says it makes a draft (mcp_tools.py install_template).
                draft=bool(
                    own is not None
                    and resolved is not None
                    and resolved.operation is not None
                    and resolved.operation.get("draft")
                ),
            )
            needs = bool(answer["waits"])
            confirmed_by_asker = answer["answer"] == "person"
        # When a reviewer's approval is asked, roles decide: a person holding the approver role in the team is not
        # asked, and the log names them as the write's approver; anyone else needs an approval token. An answer of
        # "ask the person" (a live-account test run, a chat) is the person's own yes, never a review, so holding the
        # approver role does not stand in for it. The token says whether the caller holds the cells; Approvals decide
        # is confirmed now, since the token's copy dates from when it was minted and the cell may since be unticked.
        self_approved = bool(
            needs and not confirmed_by_asker and req.approval_token is None and self.approver and self.approver(caller)
        )
        if self_approved:
            team = caller.team_id or (req.acting_for.team_id if req.acting_for else None) or row["team_id"]
            self_approved = (
                await self.own_requests.refusal(caller.tenant_id, team, caller.email, [caller.email]) is None
            )
        if (
            needs
            and confirmed_by_asker
            and req.confirmed
            and channel == CONSOLE
            and req.acting_for is not None
            and req.approval_token is None
        ):
            # A test run that asks the person: their yes on the console's card is the whole approval.
            self_approved = True
        needed = (policy["approvers"] if policy else 0) or 1
        # One person's yes is one approval, so a write that needs more waits; and what an assistant sends is not its
        # owner's yes, whatever the owner may approve.
        if needed > 1 or channel == MCP:
            self_approved = False
        if self_approved:
            row["approvers"] = [caller.email]
        approval_required = access not in WRITES or (needs and not self_approved)

        def decided(*, needs_review: bool = False, reason: str = "") -> Decided:
            return Decided(digest, needed, needs_review, reason, asker_confirms=needs and confirmed_by_asker)

        if access in WRITES and req.approval_token is None and self.send_check is not None:
            # Check before sending: a write the team's sending policy forbids, or one the check could not
            # judge, waits for a person; a write that carries an approval was decided by one and is not judged again.
            why = await self.send_check.needs_person(caller.tenant_id, caller.team_id, req.tool, req.input, digest)
            if why is not None and decide_only:
                return Allowed(call_id, True, None, decided=decided(needs_review=True, reason=why))
            if why is not None:
                row.update(decision="deny", reasons=[why])
                await record(
                    **row, outcome="refused", latency_ms=elapsed(), error={"code": NEEDS_REVIEW, "message": why}
                )
                return Refused(call_id, 409, NEEDS_REVIEW, [why])
        try:
            decision = await self.opa.decide(
                {
                    "tool": req.tool,
                    "access": access,
                    "approval_required": approval_required,
                    # From the registry, never the caller: how many distinct people the token must name.
                    "approvers_required": policy["approvers"] if policy else None,
                    "input_hash": digest,
                    "run_context": {**ctx, "sub": caller.sub},
                    "token": req.approval_token,
                    "now_ns": int(self.clock() * 1_000_000_000),
                    # Set from the route that took the call, never by the caller: the registered rule reads it.
                    "channel": channel,
                }
            )
        except ServiceUnavailable as e:
            if decide_only:
                raise  # asked before the call is made: no answer is neither a refusal nor a line in the log
            row.update(decision="deny", reasons=[e.message])
            error = {"code": ENGINE_UNAVAILABLE, "message": e.message}
            await record(**row, outcome="refused", latency_ms=elapsed(), error=error)
            return Refused(call_id, e.status, ENGINE_UNAVAILABLE, [e.message])
        row.update(decision="allow" if decision.allow else "deny", reasons=decision.reasons)
        if decide_only and not decision.allow and req.approval_token is None and set(decision.reasons) <= TOKEN_ASKED:
            # The one refusal an approval answers: the write waits for a person rather than being refused.
            return Allowed(call_id, True, None, decided=decided(needs_review=True, reason="; ".join(decision.reasons)))
        if not decision.allow:
            error = {"code": "gateway_refused", "message": "; ".join(decision.reasons)}
            await record(**row, outcome="refused", latency_ms=elapsed(), error=error)
            return Refused(call_id, 403, "gateway_refused", decision.reasons)
        asked_again = needs and not confirmed_by_asker and req.approval_token
        if asked_again and (own := await self._asker_refusal(caller.tenant_id, req)) is not None:
            # The token was valid when minted, but the person the call acts for approved it themselves and today's
            # policy no longer lets an asker decide (it changed mid-turn, or the write now needs a reviewer).
            row.update(decision="deny", reasons=[own.message])
            await record(
                **row, outcome="refused", latency_ms=elapsed(), error={"code": own.code, "message": own.message}
            )
            return Refused(call_id, own.status, own.code, [own.message])
        if req.tool in SYSTEM_TOOLS and not system_call(req.approval_token, SYSTEM_TOOLS[req.tool]):
            # The token is verified by now; it must have been minted for the one system workflow this tool serves.
            reason = f"{req.tool} is applied only by the {SYSTEM_TOOLS[req.tool]} system workflow"
            row.update(decision="deny", reasons=[reason])
            await record(
                **row,
                outcome="refused",
                latency_ms=elapsed(),
                error={"code": "system_workflow_only", "message": reason},
            )
            return Refused(call_id, 403, "system_workflow_only", [reason])
        if decide_only:
            return Allowed(call_id, True, None, decided=decided())
        if access not in WRITES:
            if (limited := await over_rate()) is not None:
                return limited
            signing, signed = SIGNED_WITH.set(None), SIGNED_AS.set(None)
            outcome = await self._run(
                resolved or Resolved(access, "local"),
                req.tool,
                args,
                own,
                key=req.key,
                caller=ToolCaller.of(
                    caller, acting_for=req.acting_for, grant=req.grant, reader=req.reader, run_context=ctx
                ),
                environment=ctx.get("environment"),
                **shown,
            )
            row["credential"], signed_in = SIGNED_WITH.get(), SIGNED_AS.get()
            row["signed_in_as"] = signed_in["login"] if signed_in else None
            SIGNED_WITH.reset(signing)
            SIGNED_AS.reset(signed)
            if hide:
                outcome = ToolOutcome(outcome.ok, scrub(outcome.output, hide), outcome.view)
            failed = _error_of(outcome)
            await self.log.record(**row, outcome="ok" if outcome.ok else "error", latency_ms=elapsed(), error=failed)
            return Allowed(call_id, outcome.ok, outcome.output, outcome.view, signed_in=signed_in)
        try:
            # The caller's lease generation arrives as the X-Lease-Generation header; the fence is checked in the
            # claim's own transaction, before the dedup lookup (ADR-0016).
            first = await self.log.claim(generation=generation, run_limit_s=self.registry.deadline(resolved), **row)
        except LeaseSupersededError:
            row.update(decision="deny", reasons=["lease superseded"])
            await self.log.record(**row, outcome="refused")
            return Refused(call_id, 409, "lease_superseded", ["lease superseded"])
        except CallAbandonedError:
            # Its caller found no record of it and moved on (a workflow's error port); running it now would act twice.
            reason = "this write's caller abandoned its key after losing the answer; it does not run"
            row.update(decision="deny", reasons=[reason])
            await self.log.record(**row, outcome="refused", error={"code": "CALL_ABANDONED", "message": reason})
            return Refused(call_id, 409, "call_abandoned", [reason])
        if first is not None:
            if first.outcome == "running":
                reason = "the same write is already running; retry after it finishes"
                # A refusal like any other, so the log, the module's Denied count and the response agree.
                row.update(decision="deny", reasons=[reason])
                error = {"code": "WRITE_IN_PROGRESS", "message": reason}
                await self.log.record(**row, outcome="in_progress", latency_ms=elapsed(), error=error)
                return Refused(call_id, 409, "write_in_progress", [reason])
            # The same approved write again: answer with the first result, run nothing.
            await self.log.record(**row, outcome="replayed", output=first.output, view=first.view, replay_of=first.id)
            return Allowed(call_id, first.outcome == "ok", first.output, first.view, replay_of=first.id)
        if (limited := await over_rate()) is not None:
            return limited
        approvers = (caller.email,) if self_approved else tuple(_approvers(req.approval_token))
        signing, signed = SIGNED_WITH.set(None), SIGNED_AS.set(None)
        outcome = await self._run(
            resolved or Resolved(access, "local"),
            req.tool,
            req.input,
            own,
            key=req.key,
            caller=ToolCaller.of(
                caller,
                approvers=approvers,
                acting_for=req.acting_for,
                grant=req.grant,
                reader=req.reader,
                run_context=ctx,
            ),
            environment=ctx.get("environment"),
            **shown,
        )
        credential, signed_in = SIGNED_WITH.get(), SIGNED_AS.get()
        SIGNED_WITH.reset(signing)
        SIGNED_AS.reset(signed)
        failed = _error_of(outcome)
        await self.log.finish(
            call_id,
            outcome="ok" if outcome.ok else "error",
            output=outcome.output,
            view=outcome.view,
            latency_ms=elapsed(),
            error=failed,
            credential=credential,
            signed_in_as=signed_in["login"] if signed_in else None,
            # Refused at sign-in for a person with no account of their own: nothing was sent, and the run waiting for
            # them sends this write again under its key once they connect.
            unsent=(failed or {}).get("code") == NOT_LINKED,
        )
        return Allowed(call_id, outcome.ok, outcome.output, outcome.view, signed_in=signed_in)
