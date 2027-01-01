"""Tool calls through the tool gateway, reads and writes alike: every tool an agent holds is a tools-service
operation (activities/tool_directory.py), and tools-service is where it runs, under the agent service's identity
and the gateway's policy. Nothing runs from the fixture catalogue here.

The gateway checks the approval token against the run's thread and step, so the executor sends both. The thread comes
from `RUN_CONTEXT` when the caller set it (the chat route does), otherwise from the LangGraph config of the node that
is running, which is how graph nodes reach the executor without the kernel's port carrying a thread id. The step is
the call's idempotency key, which a resumed call keeps across processes.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any, NotRequired, Protocol, TypedDict, cast, runtime_checkable

import httpx

from ops_agent_kernel.ports import SEARCH_GRANT, SearchGrant, ToolOutcome
from ops_contracts.chat import SignedIn
from ops_contracts.knowledge_answer import NOTHING_ANSWERS
from ops_identity import ACTING_FOR_HEADER, ACTING_FOR_NO_PERSON, ServiceCallError, ServiceClient, segment
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.logging import get_logger

from .shaper import shape_part
from .tool_directory import OperationRef, ToolDirectory, ToolsUnavailable


@dataclass(frozen=True)
class RunContext:
    thread: str | None
    act: str | None = None
    # The lease generation of the run making the call; the gateway refuses a write from a superseded owner (E2b).
    generation: int | None = None
    # The kind of run the call is made in: live runs and chats live, test runs and test chats test, and what a chat
    # starts as the chat (api/run_kind.py). None says nothing, and the gateway then treats the call as a test run's.
    environment: str | None = None
    # The engine run making the call, whose starter the call acts for; None outside a run.
    run_id: str | None = None
    # The chat turn the call belongs to; None outside a chat (a workflow's step, a schedule).
    turn: str | None = None
    # The person's message the turn answers; None outside a chat.
    message: str | None = None
    # The documents started in the turn so far: each agent's start calls by key, in the order it made them. One
    # record for the whole turn, the agents asked in it included.
    starts: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    # A call a person chose to run on the team's account in place of their own: it acts for nobody.
    team_account: bool = False
    # The account each app's calls use, app id to account name, as a step, an agent or a chat chose; tools-service
    # reads the entry for each call's own app and checks it (plugins/host.py for_call). Empty: each app's default.
    accounts: Mapping[str, str] = field(default_factory=dict[str, str])
    # The thread and run of each turn or case above a case that started it, the first one first, for Stop alone: an
    # agent turn in the case asks whether any of them was stopped. The case itself goes on, and its tool steps, writes
    # included, do not ask. Nothing is sent, claimed, recorded or allowed by these.
    starters: tuple[tuple[str, str], ...] = ()
    # The part of a document the person's message is about (common.part_limit): an edit of that document may
    # change nothing else. Sent with edit_document only, and the model has no say in it.
    only: Json | None = None


TEST, LIVE = "test", "live"


def environment_of(mode: str | None) -> str | None:
    """An engine run's mode as the kind of run its calls are made in: a test run test, a live one live."""
    return None if mode is None else TEST if mode == "test" else LIVE


RUN_CONTEXT: ContextVar[RunContext | None] = ContextVar("ops_run_context", default=None)


def current_run_context() -> RunContext:
    if (ctx := RUN_CONTEXT.get()) is not None:
        return ctx
    try:
        from langgraph.config import get_config  # noqa: PLC0415 - only graph runs have one

        configurable = get_config().get("configurable") or {}
        return RunContext(
            thread=configurable.get("thread_id"),
            act="graph",
            generation=configurable.get("lease_generation"),
            environment=environment_of(configurable.get("engine_mode")),
            run_id=configurable.get("run_id"),
        )
    except (ImportError, RuntimeError):
        return RunContext(thread=None)


@contextmanager
def acting_as(
    act: str,
    environment: str | None = None,
    accounts: Mapping[str, str] | None = None,
    turn: str | None = None,
    *,
    message: str | None = None,
    starts: dict[str, list[str]] | None = None,
    only: Json | None = None,
) -> Generator[None]:
    """Calls made inside name `act` (e.g. `agent:ag_dispute`) as their actor in the gateway's log, on the run's thread
    and lease generation, in `environment` when given, else the run's, on `accounts` (app id to account name, as
    domain/accounts.py chose them) when given, else the run's, and in the chat turn `turn`, for the person's
    message `message` and onto the record of started documents `starts`, when given, else the run's."""
    base = current_run_context()
    env = environment or base.environment
    chosen = base.accounts if accounts is None else accounts
    token = RUN_CONTEXT.set(
        replace(
            base,
            act=act,
            environment=env,
            accounts=chosen,
            turn=turn or base.turn,
            message=message or base.message,
            starts=base.starts if starts is None else starts,
            only=only or base.only,
        )
    )
    try:
        yield
    finally:
        RUN_CONTEXT.reset(token)


@contextmanager
def using_accounts(accounts: Mapping[str, str] | None) -> Generator[None]:
    """Calls made inside use `accounts` (app id to account name, as domain/accounts.py chose them, the run's own
    choice included); nothing else about the run changes."""
    base = current_run_context()
    token = RUN_CONTEXT.set(replace(base, accounts=dict(accounts or {})))
    try:
        yield
    finally:
        RUN_CONTEXT.reset(token)


@contextmanager
def outside_the_turn() -> Generator[None]:
    """Calls made inside are in no chat turn: they answer no message and start no document for one. For work the
    turn starts that others can read."""
    if (base := RUN_CONTEXT.get()) is None:
        # No turn to leave, and setting one would count this run among the starters of a case it opens.
        yield
        return
    token = RUN_CONTEXT.set(replace(base, turn=None, message=None, starts={}, only=None))
    try:
        yield
    finally:
        RUN_CONTEXT.reset(token)


@contextmanager
def on_its_own_thread(thread: str, run_id: str, generation: int) -> Generator[None]:
    """Calls made inside go under a child's thread and lease number, the two the gateway tells writes apart and fences
    them by; one never changes without the other. What was there before is kept as a starter, which Stop asks about
    (RunContext.starters)."""
    if (base := RUN_CONTEXT.get()) is None:
        # The child graph's own config names all three.
        yield
        return
    starters = base.starters
    if base.thread and base.run_id:
        starters = (*starters, (base.thread, base.run_id))
    own = replace(base, thread=thread, run_id=run_id, generation=generation, starters=starters)
    token = RUN_CONTEXT.set(own)
    try:
        yield
    finally:
        RUN_CONTEXT.reset(token)


SEARCH_TOOL = "search_knowledge"
CREATE_DOCUMENT = "create_document"
EDIT_DOCUMENT = "edit_document"


def document_start(ctx: RunContext, tool: str, key: str) -> Json:
    """What a document's start says of itself beside its turn: the message it answers and which of the agent's
    starts in the turn it is. A call sent again under its key keeps its number. Nothing for any other call."""
    if tool != CREATE_DOCUMENT or ctx.message is None:
        return {}
    made = ctx.starts.setdefault(ctx.act or "", [])
    if key not in made:
        made.append(key)
    return {"message": ctx.message, "nth": made.index(key) + 1}


def with_starts(starts: dict[str, list[str]], more: Mapping[str, list[str]]) -> None:
    """Adds to `starts` the calls `more` holds that it does not: what an agent asked in the turn started while it
    went on by itself after a pause."""
    for act, keys in more.items():
        made = starts.setdefault(act, [])
        made.extend(k for k in keys if k not in made)


class GatewayRefused(Exception):
    def __init__(self, message: str, reasons: list[str], code: str | None = None) -> None:
        super().__init__(message)
        self.reasons = reasons
        # The gateway's refusal code: needs_review is its check before sending, which waits for a person.
        self.code = code


EXPIRED = "approval token has expired"
# OPA's reason for a write sent with no token that the team's settings make wait (policy/gateway.rego).
TOKEN_MISSING = "write needs an approval token"
# What the person and the model read when a write the turn thought free is held: approvals were turned on after the
# turn read its tool list.
HELD = "this change needs approval before it runs"
# The gateway refuses a write its check before sending wants a person for with this code (tools-service send_check).
NEEDS_REVIEW_CODE = "needs_review"
# The gateway's refusals (403 and 409) that say this attempt was not sent. They come before the gateway looks for an
# earlier send of the same change, so they say nothing about one. The others mean the change may be under way: it is
# still running, or another worker went on with the run.
REFUSED_UNSENT = frozenset(
    {
        "ACCOUNT_NOT_YOURS",
        "CALL_ABANDONED",
        "FORBIDDEN",
        "GATEWAY_REFUSED",
        "MODULE_DRIFTED",
        "MODULE_NOT_PUBLISHED",
        "OPERATION_HIDDEN",
        "OWN_REQUEST",
        "PACKAGE_MISSING",
        "PLUGIN_DISABLED",
        "ROLE_REQUIRED",
        "SANDBOX_REQUIRED",
        "SCOPE_REQUIRED",
        "SYSTEM_WORKFLOW_ONLY",
        "TEAM_FORBIDDEN",
        "TEAM_REQUIRED",
    }
)
NEEDS_REVIEW = "the approval is too old to renew; it needs a fresh review"


class TokenRenewer(Protocol):
    async def renew(self, tool: str, arguments: Json, *, key: str) -> str | None:
        """A fresh token for this call while its recorded approvals stand; None otherwise."""
        ...


@dataclass(frozen=True)
class ApprovalAsk:
    """One call its approvers decided, as the gateway mints a token for it: the thread (or engine run, `run`) and
    step it waits at, the exact input, who approved, and the person who asked, when one did."""

    thread: str
    step: str
    tool: str
    input: Json
    input_hash: str
    approvers: tuple[str, ...]
    asker: str | None = None
    run: bool = False
    workflow: str = ""
    system: bool = False
    environment: str | None = None
    team: str | None = None


class TokenMinter(Protocol):
    async def approval(self, ask: ApprovalAsk) -> str: ...


@runtime_checkable
class AskerHeaders(Protocol):
    """The acting-for header for a named person, for a request made outside any run (an approval)."""

    async def for_person(self, email: str, *, tenant_id: str | None, team_id: str | None) -> dict[str, str]: ...


class ActingForHeaders(Protocol):
    """Whom a call acts for, as the header tools-service verifies (api/acting_for.py)."""

    async def headers(self, ctx: RunContext, *, tenant_id: str | None, team_id: str | None) -> dict[str, str]: ...


class GatewayAnswer(TypedDict):
    """tools-service's answer to a call (POST /v1/calls): whether it ran, the tool's own output, and a view when the
    tool drew one, and whose login of the app it ran as."""

    ok: bool
    output: JsonValue
    view: NotRequired[Json | None]
    signedIn: NotRequired[Json | None]


class Fence(TypedDict):
    """tools-service's answer to raising a thread's write fence (POST /v1/fences)."""

    generation: int


class ToolApproval(TypedDict, total=False):
    """A tool's write approval policy as tools-service answers it: how many people approve, and whether approving asks
    for a step-up."""

    approvers: JsonValue
    stepUp: JsonValue


class ToolPolicy(TypedDict):
    """tools-service's answer for one tool (GET /v1/tools/{name}), as this service reads it: its access class, its
    write approval policy, how long one call may take and what it returns. Not checked here: each reader reads a key
    as it reads any other answer, so an approval that is not an object fails at its first read."""

    access: JsonValue
    approval: NotRequired[ToolApproval | None]
    deadlineSeconds: NotRequired[JsonValue]
    outputSchema: NotRequired[JsonValue]


class GatewayClient:
    def __init__(self, tools: ServiceClient) -> None:
        """`tools` calls tools-service as this service, naming the tenant of the run it calls for; tools-service takes
        the caller from the token, never from the body (I13)."""
        self.tools = tools
        # Set by the agents service once it runs: renews an approval token that expired between decision and call.
        self.renewer: TokenRenewer | None = None
        # Set by the agents service once it runs: the token naming whom each call acts for.
        self.people: ActingForHeaders | None = None

    @property
    def http(self) -> httpx.AsyncClient:
        """The connection to tools-service, for a client with other scopes on it (the mailbox routes)."""
        return self.tools.http

    async def tool_access(self, tool: str) -> str:
        """The tool's access class as tools-service's registry has it; "unknown" when it is not registered."""
        return str((await self.tool_policy(tool))["access"])

    async def tool_policy(self, tool: str) -> ToolPolicy:
        """The tool's access class and write approval policy (`approval`: approvers, stepUp) as
        tools-service's registry has them; access "unknown" and no policy when it is not registered."""
        try:
            return await self.tools.get(f"/v1/tools/{segment(tool)}")
        except ValueError:
            return {"access": "unknown", "approval": None}  # no registered tool's name holds a slash
        except ServiceCallError as e:
            if e.status == 404:
                return {"access": "unknown", "approval": None}
            raise

    async def review_decision(self, module_id: str, decision: Json) -> None:
        """Applies a tool module review's decision in tools-service: publish the reviewed version, or return it
        to draft or withdraw it. Raises on any answer but success, so the request stays marked to apply again."""
        await self.tools.post(f"/v1/tool-modules/{segment(module_id)}/review-decisions", decision)

    async def egress_host_decision(self, decision: Json) -> None:
        """Applies an approved host in tools-service: the host joins the tenant's allow-list. Raises on any
        answer but success, so the request stays marked to apply again."""
        # The one call that claims secrets_egress:manage, so no other call of this client carries it.
        listing = replace(self.tools, scopes=[*self.tools.scopes, "secrets_egress:manage"])
        await listing.post("/v1/egress/held-hosts/decisions", decision)

    async def raise_fence(self, thread_id: str, generation: int) -> int:
        """Raises the thread's write fence in tools-service to `generation` (E2c) and returns the fence. Raises
        GatewayRefused when the fence is already higher: this generation is stale too."""
        try:
            data = cast(Fence, await self.tools.post("/v1/fences", {"thread": thread_id, "generation": generation}))
        except ServiceCallError as e:
            if e.status == 409:
                raise GatewayRefused(str(e), ["lease superseded"]) from e
            raise
        return int(data["generation"])

    async def evaluate(self, expressions: dict[str, str], values: Json) -> tuple[Json | None, str | None]:
        """A Calculate step's formulas evaluated in tools-service's sandbox (POST /v1/expressions/evaluate): their
        values by name, or None and why a formula failed. Any other refusal or no answer raises."""
        try:
            data = await self.tools.post("/v1/expressions/evaluate", {"expressions": expressions, "values": values})
        except ServiceCallError as e:
            if e.status == 400:
                return None, str(e)
            raise
        return dict(cast(dict[str, Json], data)["out"]), None

    async def signed_in(self, key: str, after: str) -> bool:
        """Whether the account a sign-in refusal named under `key` was signed in at or after `after`
        (POST /v1/sign-ins/check)."""
        found = cast(Json, await self.tools.post("/v1/sign-ins/check", {"key": key, "after": after}))
        return bool(found.get("signedIn"))

    async def abandon(self, key: str, tool: str, thread: str | None) -> Json:
        """The gateway's call under idempotency key `key`, or, when it has none, the key abandoned so that call is
        refused if it arrives later: `{abandoned, call}` (POST /v1/calls/abandon). How a workflow run settles a write
        it lost the answer to."""
        return cast(Json, await self.tools.post("/v1/calls/abandon", {"key": key, "tool": tool, "thread": thread}))

    async def decide(self, tool: str, arguments: Json, *, key: str) -> Json:
        """What the gateway would do with this call, sent nowhere (POST /v1/calls/decide): `verdict` allow,
        needs_review or refuse, with the input hash an approval binds."""
        headers, body = await self._request(tool, arguments, key=key, approval_token=None)
        # A decision runs nothing, so it searches nothing and names no grant.
        body.pop("context", None)
        return cast(Json, await self._approving().post("/v1/calls/decide", body, headers=headers))

    async def approval(self, ask: ApprovalAsk) -> str:
        """The approval token for one call its approvers decided, minted by the gateway (POST /v1/approvals), which
        holds the only signing key. `ask.asker` is the person the call acts for, sent as the acting-for token the
        gateway verifies, so it can hold the two-person rule; a refusal raises ServiceCallError with its code
        (own_request, interrupt_closed, asker_required, approver_not_recorded)."""
        headers: dict[str, str] = {}
        ctx = current_run_context()
        # The thread's team when the mint is asked outside its run (a review decision): the acting-for token and the
        # service token both name it, as the gateway requires of a person in a team.
        tenant_id, team_id = self.tools.tenant(), ask.team or self.tools.team()
        if ask.asker is not None and isinstance(self.people, AskerHeaders):
            headers = await self.people.for_person(ask.asker, tenant_id=tenant_id, team_id=team_id)
        elif ask.asker is None and self.people is not None:
            # A mint at the call (a workflow's approved write) acts for whom the call itself acts for.
            headers = await self._person_headers(ctx, tenant_id, team_id)
        if not headers:
            # No person to name: the gateway takes the marker only when agents' record names no one for the thread.
            headers = {ACTING_FOR_HEADER: ACTING_FOR_NO_PERSON}
        owner = {"runId": ask.thread} if ask.run else {"threadId": ask.thread}
        body: Json = {
            "binding": {
                **owner,
                "step": ask.step,
                "tool": ask.tool,
                "inputHash": ask.input_hash,
                "workflow": ask.workflow,
                "system": ask.system,
            },
            "input": ask.input,
            "approvers": list(ask.approvers),
            **({"environment": ask.environment} if ask.environment else {}),
            **({"turn": ctx.turn} if ctx.turn else {}),
            **({"run": ctx.run_id} if ctx.run_id else {}),
        }
        minting = replace(self._approving(), team=lambda: team_id)
        data = cast(Json, await minting.post("/v1/approvals", body, headers=headers))
        return str(data["token"])

    async def _person_headers(self, ctx: RunContext, tenant_id: str | None, team_id: str | None) -> dict[str, str]:
        """The acting-for header of a call made in `ctx`. A person who has left the team since they started the run
        is refused as the gateway refuses a call, so the model reads why and the run goes on."""
        if self.people is None:
            return {}
        try:
            return await self.people.headers(ctx, tenant_id=tenant_id, team_id=team_id)
        except Forbidden as e:
            raise GatewayRefused(e.message, [e.message], code=e.code) from e

    def _approving(self) -> ServiceClient:
        """The client for the two calls that claim tools:approve, so no other call of this client carries it."""
        return replace(self.tools, scopes=[*self.tools.scopes, "tools:approve"])

    async def written_turns(self, turns: Sequence[str]) -> list[str]:
        """Which of the replies `turns` saved a document of the person this call acts for, as Files holds it."""
        headers = await self._person_headers(current_run_context(), self.tools.tenant(), self.tools.team())
        asked = {"ids": ",".join(turns)}
        data = cast(Json, await self.tools.get("/v1/written-turns", params=asked, headers=headers))
        return [str(t) for t in cast(list[Any], data.get("turnIds") or [])]

    async def call(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> GatewayAnswer:
        try:
            return await self._call(tool, arguments, key=key, approval_token=approval_token)
        except GatewayRefused as e:
            # A resume retried or recovered after the token's TTL: renew it from the recorded approvals of this exact
            # call and try once more; past the renewal age the reviewers have to decide again.
            if EXPIRED not in e.reasons or approval_token is None or self.renewer is None:
                raise
            renewed = await self.renewer.renew(tool, arguments, key=key)
            if renewed is None:
                raise GatewayRefused(NEEDS_REVIEW, [NEEDS_REVIEW]) from e
            return await self._call(tool, arguments, key=key, approval_token=renewed)

    async def _call(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> GatewayAnswer:
        headers, body = await self._request(tool, arguments, key=key, approval_token=approval_token)
        try:
            return cast(GatewayAnswer, await self.tools.post("/v1/calls", body, headers=headers))
        except ServiceCallError as e:
            # A refusal the chat draws as a card keeps its envelope (code and details), so the card can name the app,
            # the team or the accounts; any other 403 or 409 is a refusal the model reads in words.
            if e.status in (403, 409) and e.code not in CARD_CODES:
                raise GatewayRefused(str(e), [str(r) for r in (e.details or {}).get("reasons", [])], code=e.code) from e
            raise

    async def _request(
        self, tool: str, arguments: Json, *, key: str, approval_token: str | None
    ) -> tuple[dict[str, str], Json]:
        """The headers and body of one call as the gateway reads it, for the call and for its decision alike."""
        ctx = current_run_context()
        # Counted before anything is awaited, so two starts of one step are numbered in the order they were asked.
        start = document_start(ctx, tool, key)
        # The lease generation travels as a header; the gateway fences writes on it (E2b).
        headers = {"X-Lease-Generation": str(ctx.generation)} if ctx.generation is not None else {}
        if self.people is not None:
            headers |= await self._person_headers(ctx, self.tools.tenant(), self.tools.team())
        body = {
            "tool": tool,
            "input": arguments,
            "key": key,
            "runContext": {
                "thread": ctx.thread,
                "step": key,
                "act": ctx.act,
                **({"turn": ctx.turn} if ctx.turn else {}),
                **({"run": ctx.run_id} if ctx.run_id else {}),
                **({"environment": ctx.environment} if ctx.environment else {}),
                **({"accounts": dict(ctx.accounts)} if ctx.accounts else {}),
                **start,
                **({"only": ctx.only} if ctx.only and tool == EDIT_DOCUMENT else {}),
            },
            "approvalToken": approval_token,
        }
        if (grant := SEARCH_GRANT.get()) is not None:
            body["context"] = {
                "knowledgeBases": list(grant.bases),
                **({"allTeamKnowledgeBases": True} if grant.all_team else {}),
            }
        return headers, cast(Json, body)


def step_grant(tool: str, arguments: Json) -> SearchGrant | None:
    """What a workflow's tool step may search: the bases the step itself names, for a knowledge search only. Another
    tool's input may come from a model, so it grants nothing."""
    if tool != SEARCH_TOOL:
        return None
    named = arguments.get("collections")
    bases = tuple(str(c) for c in cast(list[object], named)) if isinstance(named, list) else ()
    return SearchGrant(bases, arguments.get("allTeamKnowledgeBases") is True)


# What the model is told when the chat shows the person a card for the refusal (connection-required-card.tsx): what
# to ask of them in plain words, never the code, the link or whom it names, which the card already shows.
CARD_LINES: dict[str, str] = {
    "not_connected": "Not run: the person has not signed in to {app} with their own login. Reply with one sentence "
    "saying you carry on with this ask once they sign in from the card above; offer no other steps or help.",
    "needs_person": "Not run: this tool acts as the person, who has not signed in to {app} with their own login. "
    "Reply with one sentence saying you carry on with this ask once they sign in from the card above; offer no other "
    "steps or help.",
    "refused": "Not run: the person's {app} sign-in has ended. Reply with one sentence saying you carry on with this "
    "ask once they sign in again from the card above; offer no other steps or help.",
    "insufficient_scope": "Not run: the person's {app} sign-in does not allow this yet. Reply with one sentence "
    "saying you carry on with this ask once they sign in again from the card above; offer no other steps or help.",
    "no_person": "Not run: {app} signs in as each person, and a run nobody started acts for no one. Say in one line "
    "that an admin can set {app} to Everyone uses the team's login, or a person can start the run.",
}
# An app the team has off: the card above asks a team admin to turn it on.
APP_OFF_LINE = (
    "Not run: {app} is installed but off for this team. Reply with one sentence saying a team admin can turn it on "
    "and the person can ask from the card above, and offer to work from details they give you instead."
)
APP_OFF = "APP_OFF_FOR_TEAM"
# Two of the person's accounts fit and none is their default: the card above asks which.
CHOICE_LINE = (
    "Not run: the person has {n} {app} accounts connected and has not chosen which this uses. Reply with one sentence "
    "saying you carry on with this ask once they pick one from the card above; offer no other steps or help."
)
CHOICE = "ACCOUNT_CHOICE_NEEDED"
# The team signs in with one account and nobody has yet: the card above sends an admin to connect it.
TEAM_SIGN_IN = "NOT_SIGNED_IN"
TEAM_SIGN_IN_LINE = (
    "Not run: {app} is on for this team, but its team login is not signed in yet. Reply with one sentence saying a "
    "team admin connects it from the card above, then you carry on with this ask; offer no other steps or help."
)
# A team account whose sign-in ended (tools-service auth._team_account_stopped, which names the event its next sign-in
# reports): the card above sends an admin to sign that account in again. Any other AUTH_FAILED is read as it is.
SIGN_IN_ENDED = "AUTH_FAILED"
SIGN_IN_ENDED_LINE = (
    "Not run: {app}'s team sign-in has ended. Reply with one sentence saying a team admin signs it in again from the "
    "card above, then you carry on with this ask; do not use another account and offer no other steps or help."
)
# A tool the team turned off in its app's catalog: the card above offers Turn on <tool>, or Ask an admin.
TOOL_OFF = "TOOL_NOT_ADDED"
TOOL_OFF_LINE = (
    "Not run: {app}'s {tool} is turned off for this team. Reply with one sentence saying a team admin can turn it on "
    "from the card above, then you carry on with this ask; offer no other steps or help."
)
# The refusals the chat draws as a card (carded).
NOT_LINKED = "CONNECTION_NOT_LINKED"
CARD_CODES = (NOT_LINKED, APP_OFF, CHOICE, TEAM_SIGN_IN, SIGN_IN_ENDED, TOOL_OFF)
# Those whose card the person who asked answers; the others need the team's admin.
PERSON_CODES = (NOT_LINKED, CHOICE)


def _object(value: object) -> Json | None:
    return cast(Json, value) if isinstance(value, dict) else None


def _refusal(output: object) -> Json | None:
    """The gateway's error in a refused call's output; a refusal relayed whole nests it once more."""
    error = _object((_object(output) or {}).get("error"))
    return _object((error or {}).get("error")) or error


def asks_person(output: object) -> bool:
    """Whether a refused call's card asks the person who asked to sign in or to choose an account."""
    return (_refusal(output) or {}).get("code") in PERSON_CODES


def carded(output: object) -> str | None:
    """The plain line for a refusal the chat draws as a card (a sign-in to give, an app the team has off, or which of
    two accounts to use), or None for any other outcome, which the model reads as it is."""
    error = _refusal(output)
    if error is None or error.get("code") not in CARD_CODES:
        return None
    details = _object(error.get("details")) or {}
    if error.get("code") == SIGN_IN_ENDED:
        if details.get("account") != "team" or not _object(details.get("connectedEvent")):
            return None
        return SIGN_IN_ENDED_LINE.format(app=str(details.get("connection") or details.get("app") or "this app"))
    if error.get("code") == CHOICE:
        accounts = details.get("accounts")
        n = len(accounts) if isinstance(accounts, list) else 2
        return CHOICE_LINE.format(n=n, app=str(details.get("app") or "this app"))
    if error.get("code") == APP_OFF:
        return APP_OFF_LINE.format(app=str(details.get("app") or "this app"))
    if error.get("code") == TEAM_SIGN_IN:
        return TEAM_SIGN_IN_LINE.format(app=str(details.get("app") or "this app"))
    if error.get("code") == TOOL_OFF:
        return TOOL_OFF_LINE.format(
            app=str(details.get("app") or "this app"), tool=str(details.get("toolTitle") or "tool")
        )
    line = CARD_LINES.get(str(details.get("reason") or "not_connected"), CARD_LINES["not_connected"])
    return line.format(app=str(details.get("app") or details.get("connection") or "this app"))


def gateway_error(e: ServiceCallError) -> Json:
    """The gateway's error envelope as a tool outcome: code, message, status and details."""
    return {"code": e.code, "message": str(e), "status": e.status, **({"details": e.details} if e.details else {})}


log = get_logger(__name__)

# The statuses of a knowledge search that did not run (tools-service knowledge_tools._failed).
SEARCH_REFUSED = (400, 409, 422)
SEARCH_NOT_ALLOWED = (403, 404)
SEARCH_REFUSED_LINE = (
    "Not searched: the knowledge bases did not accept the search as it was asked. Search again with only the "
    "question, without a collection, filters or a limit; if that fails too, say you could not search for this."
)


def unsearched(output: object) -> ToolOutcome | None:
    """A knowledge search that was refused, as its turn is told of it; None for an outage or a failure with no status
    known here. The reply's own record of a call is read by whoever reads the chat, so the reason stays in the
    gateway's call log, and a base the agent may not search reads as one that holds nothing. That answer is not
    kept for the chat, so the same question is searched again once access is back; the warning is the only sign of a
    grant or a service right set up wrongly. An unknown name (404) is the model's own slip and is not warned of."""
    error = _object((_object(output) or {}).get("error")) or {}
    status = error.get("status")
    if status in SEARCH_NOT_ALLOWED:
        if status == 403:
            log.warning("knowledge_search_refused", status=status, code=error.get("code"))
        return ToolOutcome(True, {"passages": [], "note": NOTHING_ANSWERS}, keep=False)
    if status in SEARCH_REFUSED:
        said: Json = {"error": {"code": "invalid_input", "status": 422, "message": SEARCH_REFUSED_LINE}}
        return ToolOutcome(False, said, for_model=SEARCH_REFUSED_LINE, refused_as_asked=True)
    return None


# A declared result shape that draws no card in chat.
NO_CARD = "none"


class GatewayToolExecutor:
    def __init__(self, gateway: GatewayClient, directory: ToolDirectory | None = None) -> None:
        """`directory` names each operation's declared result shape (`x-ops-shape`); without it shapes are inferred."""
        self._gateway = gateway
        self._directory = directory

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        # The kernel calls only tools in the turn's grants; the gateway resolves the name in the registry and refuses
        # one it does not hold or that is hidden, unpublished or drifted.
        try:
            data = await self._gateway.call(tool, arguments, key=key, approval_token=approval_token)
        except GatewayRefused as e:
            if e.code == NEEDS_REVIEW_CODE:
                # Check before sending: the kernel pauses the turn for a person with the reason.
                why = e.reasons[0] if e.reasons else str(e)
                return ToolOutcome(False, f"This needs a person's approval first: {why}", needs_review=why)
            if approval_token is None and e.code == "gateway_refused" and TOKEN_MISSING in e.reasons:
                # The turn's tool list said this write runs freely, so it was sent with no token; the team has since
                # turned approvals on. The list is dropped, so the approval node and the next turn read the new answer,
                # and the turn pauses for approval like any write that waits.
                if (forget := getattr(self._directory, "forget", None)) is not None:
                    forget()
                return ToolOutcome(False, f"Held: {HELD}.", needs_review=HELD)
            # Back to the model as information, like any tool error; the gateway has logged the refusal. Its code is
            # kept, as a later message says by it whether the call can have been made.
            return ToolOutcome(False, {"error": f"The tool gateway refused this call: {e}.", "code": e.code})
        except ServiceCallError as e:
            # 422 invalid input and the like: the gateway's error envelope is the outcome, not an exception that
            # would end a graph run or a turn.
            refused = {"error": gateway_error(e)}
            return ToolOutcome(False, refused, for_model=carded(refused), asks_person=asks_person(refused))
        view = data.get("view")
        if isinstance(view, dict) and "part" not in view and "fields" not in view:
            # A view that is neither a part nor a record card (a code tool's run trace, {"run": ...}) has nothing to
            # draw: its output is shaped like any other result.
            view = None
        # Whose login the call ran as: kept beside the view, which a chat validates as a widget when it has no part.
        signed = data.get("signedIn")
        signed_in = SignedIn.model_validate(signed) if isinstance(signed, dict) else None
        if not data["ok"]:
            if tool == SEARCH_TOOL and (told := unsearched(data["output"])) is not None:
                return told
            out = data["output"]
            return ToolOutcome(False, out, for_model=carded(out), asks_person=asks_person(out), signed_in=signed_in)
        if data["ok"] and view is None:
            # A shaped result is drawn by the console's widget registry; the chat names it after the call (wp_<id>).
            op = await self._operation(tool)
            if tool == SEARCH_TOOL or (op is not None and op.output_shape == NO_CARD):
                # The tool draws no card of its own: a save the agent reports with its own card, for one. A knowledge
                # search is shown by the answer's citations; teams hold their own copy of that tool, which declares no
                # shape, so it is named here.
                return ToolOutcome(True, data["output"], None, signed_in=signed_in)
            part = shape_part(
                data["output"],
                part_id="",
                declared=op.output_shape if op else None,
                title=(op.title or None) if op else None,
            )
            shaped: Json = {"part": part}
            view = shaped if part is not None else None
        return ToolOutcome(bool(data["ok"]), data["output"], view, signed_in=signed_in)

    def kept(self, tool: str) -> OperationRef | None:
        """`tool` as the directory last listed it, with no call to it; None when it is not known, which a caller
        counts as a change."""
        kept = getattr(self._directory, "kept", None)
        return next((o for o in kept() if o.name == tool), None) if kept is not None else None

    async def _operation(self, tool: str) -> OperationRef | None:
        """The operation's declared result shape and title, or None without a directory or when it is down."""
        if self._directory is None:
            return None
        try:
            ops = await self._directory.operations()
        except ToolsUnavailable:
            return None
        return next((o for o in ops if o.name == tool), None)


class GatewayReplySender:
    """send_reply through the gateway; the input it sends is the one the reviewer's token was bound to."""

    def __init__(self, gateway: GatewayClient) -> None:
        self._gateway = gateway

    async def send(self, *, key: str, to: str, subject: str, body: str, approval_token: str | None = None) -> str:
        data = await self._gateway.call(
            "send_reply", {"to": to, "subject": subject, "body": body}, key=key, approval_token=approval_token
        )
        return str(cast(Json, data["output"])["reference"])
