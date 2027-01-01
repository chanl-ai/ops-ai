"""The review service's decide path: each approver approves the exact call a paused thread is waiting to make, and
once enough people have, the response carries an approval token bound to that call. The client resumes the thread
with the token in its decision, so it lands in the checkpoint and a resume after a restart still has it.

The call comes from the interrupt (`payload.call = {tool, input, step}`), the call the node will make on resume, so
the token is bound to what will run, not to a summary of it.

No route here takes the request transaction (`Tx`): each builds a review, which asks tools-service for the held
write's policy (`tool_access.policy_of`), and a decision resumes the run, which calls models and tools. Each store
read opens and closes its own transaction around those calls, so no connection is held while another service answers
(`tests/api/test_review_routes_hold_nothing.py`). A bulk decision or assignment answers per id, so one id's refusal
leaves the others decided.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from typing import Annotated, Any, TypeAlias, TypedDict, cast

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ops_policy import input_hash
from ops_service_kit.errors import ApiError, Conflict, Forbidden, NotFound
from ops_service_kit.http import Envelope, In, Json, Out
from ops_store import isolation

from ...activities.gateway import ApprovalAsk
from ...store.graphs import StoredThread
from ...store.review_assignments import ReviewAssignments
from ...store.reviews import ReviewStore
from ...store.service_events import attempts_of
from .. import engine_reviews, hitl_facade, service_events
from ..acting_for import thread_person
from ..auth import (
    Principal,
    principal,
    reader_of,
    reader_teams,
    require_reviews_decide,
    require_step_up,
    review_teams,
    workspace_step_up,
)
from ..deps import Runtime, runtime
from ..envelope import ok
from ..helper_change import require_sight
from ..option_inputs import held_steps
from ..review_answers import answer_hash, changed_inputs, tell
from ..review_sla import sla_hours
from ..run_kind import kind_of
from ..runs import config, graph_store, pending, resolve
from ..schemas import Approval, BulkResult, Review, ReviewList
from ..tool_access import one_read_per_tool, policy_of

router = APIRouter(prefix="/v1/threads", dependencies=[Depends(principal)])
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040
# The console's reads of Human Tasks name customers, proposals and evidence, so they need reviews.view where the request
# acts; a chat user holds none and reads its own task cards inside its chat thread. The decisions keep `Me`: who decides
# is checked per review (check_thread_decider), which lets the person a chat card asks decide it.
Reader: TypeAlias = Annotated[Principal, Depends(reader_of("reviews"))]  # noqa: UP040


class ApprovalInput(In):
    step_up_token: str | None = None
    # The step the approval is for (`Review.approvalId`), refused with `approval_changed` when it is no longer the
    # latest. Left out, the approval is for the step that waits.
    approval_id: str | None = None


@router.post("/{thread_id}/approvals", response_model=Envelope[Approval])
async def approve(rt: Rt, me: Me, thread_id: str, body: ApprovalInput) -> JSONResponse:
    return ok(await record_approval(rt, me, thread_id, body.step_up_token, approval_id=body.approval_id))


class ApprovalOut(TypedDict):
    """An approval as the route answers it (schemas.Approval): who has approved, how many must, the hash the token
    binds, and the token once enough have."""

    approvers: list[str]
    needed: int
    inputHash: str
    approvalToken: str | None


async def record_approval(
    rt: Runtime,
    approver: Principal,
    thread_id: str,
    step_up_token: str | None,
    *,
    call: Json | None = None,
    approval_id: str | None = None,
    review: str | None = None,
    option: Json | None = None,
    held: Sequence[str] = (),
    reason: str | None = None,
) -> ApprovalOut:
    """Records `approver`'s approval of the call the thread waits on; the token is set once as many distinct people as
    the operation's policy names have given the same answer. `call` is the one a decision chose when the step offers
    options (a levy review's hold or flag), with the `option` itself, the steps of every call the review may send
    (`held`), the id of the step it decides (`review`) and its `reason`; else the payload's `call`."""
    row, graph = await resolve(rt, thread_id)
    state = await graph.aget_state(config(thread_id))
    waiting = pending(state)
    if call is None and waiting and (helper := hitl_facade.nested_thread(waiting[0])) is not None:
        # As in a decision: the turn waits on a helper agent's call, so the approval is of the helper's step.
        return await record_approval(rt, approver, helper, step_up_token, approval_id=approval_id)
    if approval_id:
        await hitl_facade.check_latest(rt, thread_id, approval_id, waiting)
    # The checkpoint's value as it is: a payload or call that is not an object fails its first read, as it did.
    if call is None:
        call = cast(Json | None, cast(Json, waiting[0]["payload"]).get("call")) if waiting else None
    if call is None:
        raise Conflict("This thread is not waiting on a call to approve.", code="nothing_to_approve")
    payload: Json = cast(Json, waiting[0]["payload"]) if waiting else {}
    if not hitl_facade.sent_by_tools(payload):
        await hitl_facade.check_thread_decider(rt, approver, row, payload, [call])
        raise Conflict(
            "A plan needs no approval before its decision: POST /reviews/{threadId}/decision.",
            code="nothing_to_approve",
        )
    policy = await policy_of(rt, cast(str, call["tool"]))
    # Every route that records an approval passes through the one decider check: the asker alone for a card the person
    # answers (ask_first), else a reviewer of the card's role who is not its asker unless they hold Approvals decide.
    await hitl_facade.check_thread_decider(rt, approver, row, payload, [call])
    require_sight(approver, row)
    if policy.step_up or workspace_step_up(approver):
        require_step_up(rt, approver.email, step_up_token)
    digest = input_hash(call["input"])
    # Two approvers means two people: approving the same input again does not count as the second. Only approvals
    # of this exact input count: an approval of an earlier draft of the call is not one of these.
    step, tool = cast(str, call["step"]), cast(str, call["tool"])
    reviews, needed = ReviewStore(graph_store(rt).engine), policy.approvers
    asked = str(waiting[0]["id"]) if waiting else None
    review = review or asked or step
    answer = answer_hash({"decision": "approved", "option": option and option.get("name"), "call": call})
    approvers = await reviews.approve(
        thread_id,
        step,
        approver.email,
        digest,
        needed=needed,
        # The time of another step, once this one was decided, would clear the approvals its call was sent with.
        asked_at=state.created_at if asked == review else None,
        review=review,
        answer=answer,
        others=held or held_steps(payload),
    )
    if approvers is None:
        raise Forbidden("You already approved this; a second, different person has to approve it.")
    told = partial(
        tell,
        reviews.engine,
        thread_id=thread_id,
        team_id=str(row["team_id"]),
        run_id=None,
        review=review,
        by=approver.email,
        answer=answer,
        said={
            "option": str(option.get("label") or str(option["name"]).capitalize()) if option else None,
            "changes": changed_inputs((option or payload).get("call"), call),
            "reason": reason,
        },
    )
    if len(approvers) < needed:
        await told()
        return {"approvers": approvers, "needed": needed, "inputHash": digest, "approvalToken": None}
    token = None
    try:
        if rt.approvals is not None:
            # The gateway holds the only key that signs approvals: it decides the call again and refuses one it would
            # not run (the asker approving their own write, a step that sent another write), with its own status.
            # The person the interrupt names, else the one the waiting turn acts for: the person the gateway holds the
            # two-person rule to, read as its own record of the thread is (routers/tool_uses.py).
            requested, store = hitl_facade.requester_of(row, payload), graph_store(rt)
            named = not requested.startswith("workflow:")
            asker = requested if named else await thread_person(store.engine, store, thread_id)
            ask = ApprovalAsk(
                thread_id,
                step,
                tool,
                cast(Json, call["input"]),
                digest,
                tuple(approvers),
                asker=asker,
                environment=await kind_of(store, StoredThread.model_validate(row)),
                team=str(row["team_id"]),
            )
            token = await rt.approvals.approval(ask)
    finally:
        # Nothing is sent without a token, so the review takes another answer again, unless it was decided meanwhile.
        if token is None and review not in await reviews.decisions_of(thread_id):
            await reviews.reopen(thread_id, review)
            await told(unsent=True)
    return {"approvers": approvers, "needed": needed, "inputHash": digest, "approvalToken": token}


# The console's Reviews routes (see hitl_facade): runtime review steps as `Review` rows, and decide-then-resume.
console_router = APIRouter(prefix="/reviews", dependencies=[Depends(principal)])


class ReviewDecisionInput(In):
    """The console's `ReviewDecisionInput`. Conditions, acting-as and test cases apply to other review kinds and are
    accepted and ignored here, so one decide call serves every kind."""

    decision: str
    reason: str | None = None
    step_up_token: str | None = None
    # A step with options: the inputs the reviewer set, validated against the option's declaration;
    # `amount` is the console's shorthand for the one input so named.
    inputs: dict[str, Any] | None = None
    amount: float | None = None
    # "Allow for this chat": kept for the conversation the task was held in; the tools service decides each call.
    for_chat: bool = False
    # The waiting step the decision is for (`Review.approvalId`, `ApprovalWidget.approvalId`); a step that is no longer
    # waiting is refused with `approval_changed`. Left out, the decision is for the step that waits.
    approval_id: str | None = None
    conditions: list[dict[str, Any]] | None = None
    acting_as_id: str | None = None
    add_test_case: bool | None = None


class ReviewsQuery(BaseModel):
    view: str = "open"
    page: int = 1
    pageSize: int = 25  # noqa: N815 - the console's query parameter
    search: str | None = None
    risk: list[str] = Field(default_factory=list[str])
    workflowId: list[str] = Field(default_factory=list[str])  # noqa: N815
    kind: list[str] = Field(default_factory=list[str])
    agentSlug: list[str] = Field(default_factory=list[str])  # noqa: N815
    status: list[str] = Field(default_factory=list[str])
    # "case" orders the view by case and names each row's case.
    group: str | None = None


@console_router.get("", name="list", tags=["tasks"], response_model=Envelope[ReviewList])
async def list_reviews(rt: Rt, me: Reader, q: Annotated[ReviewsQuery, Query()]) -> JSONResponse:
    """Human Tasks: one page of every review the team may see, with counts per view, facets and stats. The page is cut
    after merging three sources in Python (hitl_facade.list_reviews): graph threads waiting on a person, agent and
    workflow publish requests, and workflow runs waiting on a review step. They live in different tables (a thread's
    pending step is in its checkpoint, not a column), so no one query can sort and count them together, and the counts
    and facets cover every row, not the page. Each source therefore reads at most `review_list_rows_per_source` rows
    (Settings), newest first, logging `review_source_capped` at the cap; the decisions and policies read are those of
    the rows kept. The route stays off `Tx`: building a review asks tools-service for its write policy, so it holds
    two transactions, 2 by design: one to read what the reviews name, then, once tools-service has answered with none
    open, one to build the list."""
    filters = {"risk": q.risk, "workflowId": q.workflowId, "kind": q.kind, "agentSlug": q.agentSlug, "status": q.status}
    with one_read_per_tool():
        reads = await hitl_facade.read_then_ask(rt)
        async with isolation.request_transaction():
            rows = await hitl_facade.list_reviews(
                rt,
                view=q.view,
                filters=filters,
                search=q.search,
                page_no=q.page,
                size=q.pageSize,
                me=frozenset({me.email, me.name}),
                group=q.group,
                teams=reader_teams(me),
                approver=me,
                reads=reads,
            )
    rows["data"] = [hitl_facade.as_seen_by(me, r) for r in rows["data"]]
    return ok(rows)


async def _with_can_decide(rt: Runtime, me: Principal, review: hitl_facade.Review) -> hitl_facade.Review:
    """The review with whether the caller may decide it now: the console shows Approve and Reject only then."""
    waiting = review.get("status") in ("pending", "in_review")
    return hitl_facade.with_rights(me, review, waiting and await hitl_facade.can_decide(rt, me, str(review["id"])))


@console_router.get("/by-run-key/{run_key:path}", name="get_by_run", tags=["tasks"], response_model=Envelope[Review])
async def get_review_by_run_key(rt: Rt, me: Reader, run_key: str) -> JSONResponse:
    """The review of the run a service event started in its handler, by its run key `<event>:<key>`: the step
    it waits on, else its latest decision. A service links to it before the run exists, so it names the key, not the
    step; a team that cannot see the run gets not found, as for the step itself."""
    event = run_key.split(":", 1)[0]
    handler = service_events.handler_ids(rt).get(event)
    runs = await attempts_of(rt.db, handler, run_key) if handler else []
    if not runs:
        raise NotFound("Review")
    latest = max(runs, key=lambda r: (r["created_at"], r["run_key"]))
    review = await hitl_facade.with_assignee(rt, await hitl_facade.get_review(rt, str(latest["id"])))
    return ok(hitl_facade.as_seen_by(me, await _with_can_decide(rt, me, review)))


class QueuePlace(Out):
    # None when the review is not in the view (decided, or filtered out); total is the view's size either way.
    position: int | None
    total: int
    previous: str | None
    next: str | None


@console_router.get("/{review_id}/place", name="get_queue_place", tags=["tasks"], response_model=Envelope[QueuePlace])
async def get_queue_place(
    rt: Rt, me: Reader, review_id: str, view: str = "open", group: str | None = None
) -> JSONResponse:
    """Where the review sits in a Human Tasks view (open by default): position, total and the reviews either side;
    `group=case` in the order the queue grouped by case lists them."""
    with one_read_per_tool():
        # Only the overdue view builds reviews, so only it asks tools-service (two transactions, as the list holds);
        # the others word a deadline from the review policy, read first so none is open while platform-service answers.
        if view != "overdue":
            await sla_hours(rt)
            async with isolation.request_transaction():
                return ok(await hitl_facade.queue_place(rt, review_id, view, group))
        reads = await hitl_facade.read_then_ask(rt)
        async with isolation.request_transaction():
            return ok(await hitl_facade.queue_place(rt, review_id, view, group, reads))


@console_router.get("/{thread_id}", name="get_review", tags=["tasks"], response_model=Envelope[Review])
async def get_review(rt: Rt, me: Reader, thread_id: str) -> JSONResponse:
    with one_read_per_tool():
        return ok(hitl_facade.as_seen_by(me, await hitl_facade.review_for(rt, me, thread_id)))


@console_router.post("/{thread_id}/decision", name="decide", tags=["tasks"], response_model=Envelope[Review])
async def decide(rt: Rt, me: Me, thread_id: str, body: ReviewDecisionInput) -> JSONResponse:
    """Decides one review. Approving a document read answers 400 `required_fields_empty` (`details.fields` names the
    keys) while a required field has no value, for a read no model reply answered, or for any read when the team chose
    `every` in confirmNeedsRequired."""
    review = await hitl_facade.decide(
        rt,
        me,
        thread_id,
        decision=body.decision,
        reason=body.reason or None,
        step_up_token=body.step_up_token,
        amount=body.amount,
        inputs=body.inputs,
        for_chat=body.for_chat,
        approval_id=body.approval_id,
    )
    # A decision posted again reaches here only for someone who may decide the task (hitl_facade.decide).
    return ok(hitl_facade.as_seen_by(me, review))


@console_router.post("/{thread_id}/team-account", name="run_as_team", tags=["tasks"], response_model=Envelope[Review])
async def run_as_team_account(rt: Rt, me: Me, thread_id: str) -> JSONResponse:
    """Run as the team account: a run waiting for a person's own account of an app goes on with the app's team account,
    for a person who may use it (connections.run), on an app that has one."""
    return ok(hitl_facade.as_seen_by(me, await engine_reviews.run_as_team_account(rt, me, thread_id)))


class BulkDecisionInput(In):
    ids: list[str]
    decision: str
    reason: str | None = None
    step_up_token: str | None = None
    # The waiting step each id is decided for, by review id; a row whose step has changed is skipped with its reason.
    approval_ids: dict[str, str] | None = None


class AssignInput(In):
    ids: list[str] = Field(min_length=1, max_length=200)
    # A person's email; the caller when left out (Assign to me).
    assignee: str | None = Field(default=None, min_length=3, max_length=320)


@console_router.post("/bulk-decision", name="bulk_decide", tags=["tasks"], response_model=Envelope[BulkResult])
async def bulk_decide(rt: Rt, me: Me, body: BulkDecisionInput) -> JSONResponse:
    """Decides each review as one decision would, each checked by that decision's own decider rule, so a reviewer
    of the review's team decides it whatever team they act in. Someone who decides reviews in no team and decided none
    of these (an ask-the-person asker answers their own) is refused (403), as a single decision refuses them; anyone
    else gets a result per id."""
    updated: list[str] = []
    skipped: list[dict[str, str]] = []
    for thread_id in body.ids:
        name = (body.approval_ids or {}).get(thread_id)
        try:
            await hitl_facade.decide(
                rt,
                me,
                thread_id,
                decision=body.decision,
                reason=body.reason,
                step_up_token=body.step_up_token,
                approval_id=name,
                skip_stale=True,
            )
            updated.append(thread_id)
        except ApiError as e:
            skipped.append({"id": thread_id, "reason": e.message})
    if not updated and not (teams := review_teams(me)):
        require_reviews_decide(teams, me.team_id or "", "these tasks")
    return ok({"updated": updated, "skipped": skipped})


@console_router.post("/assign", name="assign", tags=["tasks"], response_model=Envelope[BulkResult])
async def assign(rt: Rt, me: Me, body: AssignInput) -> JSONResponse:
    """Assigns each open review to `assignee`, the caller when left out. Only someone who may decide a review
    assigns it; assigning routes the review and changes nothing about who may decide it. Someone whose role decides
    no reviews in the team they act in is refused outright (403); anyone else gets a result per id."""
    require_reviews_decide(review_teams(me), me.team_id or "", "these tasks")
    to = (body.assignee or me.email).strip()
    updated: list[str] = []
    skipped: list[dict[str, str]] = []
    for review_id in body.ids:
        try:
            review = await hitl_facade.get_review(rt, review_id)
        except ApiError as e:
            skipped.append({"id": review_id, "reason": e.message})
            continue
        if review.get("status") not in ("pending", "in_review"):
            skipped.append({"id": review_id, "reason": "It is already decided."})
        elif not await hitl_facade.can_decide(rt, me, review_id):
            skipped.append({"id": review_id, "reason": "Only someone who may decide it assigns it."})
        else:
            await ReviewAssignments(rt.db).assign(str(review["id"]), to, by=me.email)
            updated.append(review_id)
    return ok({"updated": updated, "skipped": skipped})
