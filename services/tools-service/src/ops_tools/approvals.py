"""Approval tokens are minted here and nowhere else (docs/design/agents-v2/tool-gateway.md, "Interfaces").

`POST /v1/calls/decide` answers what `POST /v1/calls` would do with a call, from the same function (`GatewayCalls.call`
with `decide_only`), and sends nothing. `POST /v1/approvals` mints the token for one call once its approvers are
recorded: the call is decided again, the person it acts for may approve it only as the tenant's approval policy lets
an asker decide, and a step whose write already ran under another input is closed. The signing key is the gateway's
alone; OPA verifies with the same key at the call.

Only a service token holding `tools:approve` (agents-service alone) reaches either route. A mint names the person the
call acts for (X-Acting-For), so the own-request rule always has an asker to hold, and every approver it names must be
one agents-service recorded a review for, on this thread, step and input: agents-service owns the review rows, so the
gateway asks it (`ReviewApprovals`) and mints nothing when it cannot.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal, Protocol, cast

from pydantic import Field, model_validator

from ops_identity import (
    ActingForPerson,
    Principal,
    ServiceCallError,
    ServiceClient,
    ServiceUnreachable,
)
from ops_policy import input_hash
from ops_policy.approval import Binding, mint_approval
from ops_service_kit.errors import Conflict, Forbidden, ServiceUnavailable, Unprocessable
from ops_service_kit.http import In, Json, Out

from .gateway_calls import Allowed, CallRequest, Decided, GatewayCalls, Outcome, Refused
from .modules.directory import Sees
from .store import CallLog

APPROVE_SCOPE = "tools:approve"


def require_approve_scope(caller: Principal) -> None:
    """Deciding a call for a review and minting its approval are agents-service's, through the scope only it holds."""
    if APPROVE_SCOPE not in caller.scopes:
        raise Forbidden(
            f"Deciding and approving calls take a service token with the {APPROVE_SCOPE} scope.",
            code="scope_required",
            details={"scope": APPROVE_SCOPE},
        )


@dataclass(frozen=True)
class RecordedReview:
    """What agents-service records of one call's review: who approved this exact input, and the person the thread
    acts for (its owner, or the engine run's starter), None when no person started it."""

    approvers: frozenset[str]
    asked_by: str | None = None


class ReviewApprovals(Protocol):
    async def of_input(self, caller: Principal, thread: str, step: str, digest: str) -> RecordedReview:
        """The review agents-service records for this exact input of the call `step` on `thread`."""
        ...


class AgentsReviewApprovals:
    """agents-service's `GET /v1/review-approvals`, asked as this service holding `agents:view` for the caller's
    tenant and team. No answer is no approval."""

    def __init__(self, agents: ServiceClient) -> None:
        self.agents = agents

    async def of_input(self, caller: Principal, thread: str, step: str, digest: str) -> RecordedReview:
        params = {"thread": thread, "step": step, "inputHash": digest}
        try:
            found = await self.agents.get(
                "/v1/review-approvals", tenant=caller.tenant_id, team=caller.team_id, params=params
            )
        except (ServiceCallError, ServiceUnreachable) as e:
            raise ServiceUnavailable(
                "agents-service did not say who approved this call, so no approval is given; try again shortly.",
                code="review_approvals_unavailable",
            ) from e
        answer = cast(Json, found)
        asked_by = answer.get("askedBy")
        return RecordedReview(
            frozenset(str(a) for a in cast(list[str], answer["approvers"])), str(asked_by) if asked_by else None
        )


class StaticReviewApprovals:
    """The same recorded approvers for every call: for tests, where no agents-service runs."""

    def __init__(self, approvers: Iterable[str], asked_by: str | None = None) -> None:
        self.approvers = frozenset(approvers)
        self.asked_by = asked_by

    async def of_input(self, caller: Principal, thread: str, step: str, digest: str) -> RecordedReview:
        del caller, thread, step, digest
        return RecordedReview(self.approvers, self.asked_by)


class DecideResult(Out):
    """`POST /v1/calls/decide`: whether the call would run, wait for a person, or be refused, and what an approval of
    it would be bound to. `code` is the refusal's code, as `POST /v1/calls` would answer it."""

    verdict: Literal["allow", "needs_review", "refuse"]
    reason: str
    input_hash: str
    approvers_needed: int
    editable: bool
    code: str | None = None


def decide_result(outcome: Outcome, digest: str) -> DecideResult:
    if isinstance(outcome, Refused):
        reason = "; ".join(outcome.reasons)
        return DecideResult(
            verdict="refuse", reason=reason, input_hash=digest, approvers_needed=0, editable=False, code=outcome.code
        )
    found = outcome.decided or Decided(digest, 0)
    return DecideResult(
        verdict="needs_review" if found.needs_review else "allow",
        reason=found.reason,
        input_hash=found.input_hash,
        approvers_needed=found.approvers_needed,
        # A person reviewing a held write may change its input before approving; the approval binds what they send.
        editable=found.needs_review,
    )


class ApprovalBindingIn(In):
    thread_id: str | None = Field(default=None, alias="threadId", min_length=1)
    run_id: str | None = Field(default=None, alias="runId", min_length=1)
    step: str = Field(min_length=1, max_length=200)
    tool: str = Field(min_length=1, max_length=64)
    input_hash: str = Field(alias="inputHash", min_length=1)
    # The workflow whose run the write is in, and whether the platform owns it (the token's `system` claim).
    workflow: str = ""
    system: bool = False

    @model_validator(mode="after")
    def _one_owner(self) -> ApprovalBindingIn:
        if (self.thread_id is None) == (self.run_id is None):
            raise ValueError("name exactly one of threadId and runId")
        return self


class ApprovalIn(In):
    binding: ApprovalBindingIn
    # The call's input, decided again here; its hash must be the binding's.
    input: Json
    # The run the call is made in, as POST /v1/calls' runContext carries it: it picks the account, and so the answer.
    environment: str | None = None
    accounts: dict[str, str] | None = Field(default=None, max_length=50)
    # The chat turn and the run of the call, as runContext carries them.
    turn: str | None = None
    run: str | None = None
    approvers: list[str] = Field(min_length=1, max_length=20)


class ApprovalToken(Out):
    token: str
    expires_at: str


class ApprovalMint:
    def __init__(
        self,
        calls: GatewayCalls,
        log: CallLog,
        key: str,
        ttl_s: int,
        clock: Callable[[], float] = time.time,
        *,
        reviews: ReviewApprovals | None = None,
    ) -> None:
        """`reviews` answers who approved a call; without it no approval is minted."""
        self.calls = calls
        self.log = log
        self.key = key
        self.ttl_s = ttl_s
        self.clock = clock
        self.reviews = reviews

    async def mint(
        self,
        caller: Principal,
        body: ApprovalIn,
        acting: ActingForPerson | None,
        *,
        no_person: bool = False,
        sees: Sees | None = None,
    ) -> ApprovalToken:
        """`acting` is the person X-Acting-For names; `no_person` is the header's `no-person` marker, for a thread no
        person started, accepted only when agents-service's record names no one. `sees` is the caller's team's view
        of the modules, the one the call itself is held to: no approval is minted for a tool outside it."""
        b = body.binding
        thread = b.thread_id or b.run_id or ""
        if input_hash(body.input) != b.input_hash:
            raise Unprocessable("The input sent is not the input this approval names.", code="input_hash_mismatch")
        if self.reviews is None:
            raise ServiceUnavailable(
                "This gateway cannot read who approved a call.", code="review_approvals_unavailable"
            )
        recorded = await self.reviews.of_input(caller, thread, b.step, b.input_hash)
        if acting is None and (not no_person or recorded.asked_by is not None):
            # The marker never stands in for a person: a thread a person started names them, so their own approval
            # is held to the two-person rule.
            raise Forbidden(
                "An approval names the person the call acts for (X-Acting-For), so their own approval can be checked; "
                "no-person is only for a thread no person started.",
                code="asker_required",
            )
        if acting is not None and recorded.asked_by and acting.email.lower() != recorded.asked_by.lower():
            # Naming someone other than the recorded asker would hold the wrong person to the own-request rule.
            raise Forbidden(
                "X-Acting-For names someone other than the person who asked for this call.", code="asker_mismatch"
            )
        if invented := sorted(set(body.approvers) - recorded.approvers):
            raise Conflict(
                "An approver named here has no recorded approval of this call.",
                code="approver_not_recorded",
                details={"approvers": invented},
            )
        ran = [
            c
            for c in await self.log.for_thread(thread, tenant_id=caller.tenant_id)
            if c.step == b.step and c.effect and c.input_hash != b.input_hash
        ]
        if ran:
            # The step sent its write already, with another input: nothing this approval names can run any more.
            raise Conflict(
                "This step already sent its write, so the approval is closed. Ask for a new review of the new call.",
                code="interrupt_closed",
            )
        run_context: Json = {"thread": thread, "step": b.step}
        if body.environment:
            run_context["environment"] = body.environment
        if body.accounts:
            run_context["accounts"] = dict(body.accounts)
        if body.turn:
            run_context["turn"] = body.turn
        if body.run:
            run_context["run"] = body.run
        req = CallRequest(tool=b.tool, input=body.input, key=b.step, run_context=run_context, acting_for=acting)
        decided = await self.calls.call(caller, req, sees=sees, decide_only=True)
        if isinstance(decided, Refused):
            raise Forbidden(
                f"This call is refused, so no approval is given: {'; '.join(decided.reasons)}", code=decided.code
            )
        assert isinstance(decided, Allowed)
        confirms = decided.decided is not None and decided.decided.asker_confirms
        if confirms and (acting is None or acting.email.lower() not in {a.lower() for a in body.approvers}):
            # "Ask the person" is that person's answer: nobody else's approval stands in for it.
            raise Forbidden("Only the person who asked can answer this.", code="not_the_asker")
        if acting is not None and not confirms:
            # can()'s own_request refusal: the asker decides their own write only while they hold Approvals · decide
            # in their team, asked of platform-service now.
            own = await self.calls.own_requests.refusal(
                caller.tenant_id, acting.team_id, acting.email, body.approvers, what="this write"
            )
            if own is not None:
                raise own
        now = self.clock()
        binding = Binding(
            thread, b.step, b.tool, b.input_hash, list(body.approvers), workflow=b.workflow, system=b.system
        )
        token = mint_approval(binding, self.key, ttl_s=self.ttl_s, now=now)
        expires = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + self.ttl_s))
        return ApprovalToken(token=token, expires_at=expires)
