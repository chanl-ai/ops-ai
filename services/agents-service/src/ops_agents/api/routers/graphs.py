"""The four calls every graph runs through, mirroring LangGraph Server: create a thread, stream a run (with an input
or a resume), read the thread's state, list threads. Chat agents and workflows are both graphs here; the only
difference is which graph a thread was created for.

Each streamed event has one shape: `{event, runId, seq, node?, data?}` with `event` one of run_start, node_start,
node_end, text, tool_start, tool_end, interrupt, end, error.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import nullcontext
from decimal import Decimal
from typing import Annotated, Any, Literal, TypeAlias, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from langgraph.types import Command
from pydantic import Field
from sse_starlette import EventSourceResponse

from ops_agents.graphs.definition import InvalidDefinitionError, WorkflowDefinition, validate
from ops_agents.graphs.metering import budget_from
from ops_contracts.chat import BudgetAnswer, ChatThread, ChatThreadInput, SendInput, ThreadList
from ops_identity.fastapi import Tx
from ops_service_kit.errors import (
    Conflict,
    Forbidden,
    NotFound,
    TooManyRequests,
    Unprocessable,
    ValidationFailed,
)
from ops_service_kit.http import Envelope, In, Json, ListResult
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.listing import ListQuery
from ops_service_kit.narrow import an_object, json_object
from ops_store import isolation

from ...store.graphs import KIND, TOOLS_ALLOWED, StoredThread
from ...store.leases import LeaseHeldError
from ...store.thread_list import threads_page
from .. import hitl_facade
from ..agent_calls import agent_team
from ..agent_input import check_input, is_agent_graph, turn_input
from ..agent_registry import live_agent, refuse_new_turns, registry
from ..auth import (
    Principal,
    graph_target,
    person_email,
    principal,
    require_agent_reach,
    require_agent_turn,
    require_builder,
    require_chat_use,
    require_key_reaches,
    require_runs_start,
    require_step_up,
    started_by,
)
from ..chat_budget import cap_at_agent, run_api_answer
from ..chat_threads import CHAT_GRAPH, chat_row, may_read_thread, seen_by, thread_reader
from ..child_runs import acting_for
from ..deps import Runtime, runtime
from ..envelope import ok
from ..event_log import REVIEW_KINDS
from ..publish_policy import decide
from ..review_text import describe_call, operations
from ..run_person import asker_of_thread
from ..runs import config, definition, execute, graph_store, pending, require_graphs, resolve
from ..schemas import (
    SSE_RESPONSE,
    GraphPublished,
    GraphVersion,
    Migrated,
    RunJournalEntry,
    RunStopping,
    ThreadCreated,
    ThreadState,
    ThreadView,
)
from ..sse import event_stream
from ..timers import sla_view
from ..turn_stop import request_stop, stop_of
from ..usage import budget_view, totals_view
from ..workflow_registry import held as registry_held
from ..workflow_registry import move_pointer, thread_pin
from . import chat as chat_routes
from .chat import conversation_turn

router = APIRouter(prefix="/v1/threads", dependencies=[Depends(principal)])
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040

# Fan-out across attachments runs at most this many tasks at once (LangGraph's own concurrency limit).
MAX_CONCURRENCY = 4
RECURSION_LIMIT = 60


class BudgetInput(In):
    """Caps for one thread (E12); an unset cap does not limit. Cost is in the price table's currency."""

    max_calls: int | None = Field(default=None, ge=0)
    max_tokens: int | None = Field(default=None, ge=0)
    max_cost: Decimal | None = Field(default=None, ge=0)


class ThreadInput(In):
    # The graph to run, or `chat` for a conversation: exactly one of the two.
    graph: str | None = None
    # A conversation's start: its agent (the team's default when left out), bases, title, attachments, overrides.
    chat: ChatThreadInput | None = None
    metadata: dict[str, Any] = Field(default_factory=dict[str, Any])
    # For a definition-built workflow: the version to pin; the latest when left out.
    version: int | None = None
    # Channels: the key of what started the case. A thread with this key is returned instead of a new one (E6).
    external_key: str | None = None
    deployment_id: str | None = None
    # Pauses the thread for a person when spent (E12); a deployment's default applies when left out.
    budget: BudgetInput | None = None


class MigrateInput(In):
    to_version: int


class PublishInput(In):
    definition: dict[str, Any]


class Decision(In):
    decision: Literal["approved", "rejected"]
    reason: str | None = None
    step_up_token: str | None = None
    # From POST /v1/threads/{id}/approvals. It stays in the journaled resume input on purpose: a sweeper replaying a
    # crashed resume needs it, and it only authorises the one call it is bound to, until it expires.
    approval_token: str | None = None
    # Answering a budget_exhausted pause: approved with new caps continues, rejected stops the case (E12).
    budget: BudgetInput | None = None
    # A conversation's budget pause the answer was made on; a newer pause answers 409 `stale_pause`.
    pause_id: str | None = None


class TurnMessage(In, SendInput):
    """A conversation's next message: the person's text, and what the chat's composer adds to it."""


class RunInput(In):
    run_id: str | None = None
    input: dict[str, Any] | None = None
    # A conversation's turn; exactly one of input, message and resume. A conversation takes no input (409
    # chat_needs_message) and any other thread no message (422).
    message: TurnMessage | None = None
    resume: Decision | None = None


_store = graph_store
_config = config
_pending = pending
_definition = definition
_thread = resolve


def with_children(values: Json, meta: Json) -> Json:
    """The state with each child case's current outcome (hitl_facade.children_view): a child finishing after the
    parent's run ended writes its outcome back to the checkpoint when the parent's lease is free, and to the meta
    always, so the meta is read over the values here."""
    children = hitl_facade.children_view(values, meta)
    return {**values, "children": [*children]} if children is not None else values


def thread_view(row: Json, me: Principal) -> Json:
    meta = row["meta"]  # a chat's bases named to a knowledge reader only
    return {
        "threadId": row["id"],
        "graph": row["graph"],
        "version": row["version"],
        "metadata": seen_by(me, meta),
        "status": row["status"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


@router.post(
    "",
    name="create",
    tags=["threads"],
    response_model=Envelope[ThreadCreated | ChatThread],
    status_code=201,
    responses={200: {"model": Envelope[ThreadCreated], "description": "An existing thread with that external key"}},
)
async def create_thread(rt: Rt, me: Me, body: ThreadInput) -> JSONResponse:
    """A conversation (`chat`) is started by the chat's own start, off the request transaction since it asks
    kb-service for the bases; it answers the conversation. Any other thread and its budget are written in one request
    transaction, so a failure between the two leaves no thread without its budget; nothing there calls another
    service, the key admission port answers in this process."""
    if (body.graph is None) == (body.chat is None):
        raise ValidationFailed("Send exactly one of graph or chat.")
    if body.chat is not None:
        return await chat_routes.create_thread(rt, me, body.chat)
    async with isolation.request_transaction():
        return await _create_graph_thread(rt, me, body, body.graph or "")


async def _create_graph_thread(rt: Runtime, me: Principal, body: ThreadInput, graph_name: str) -> JSONResponse:
    agent_id = graph_name.removeprefix("agent:") if graph_name.startswith("agent:") else None
    owners = await registry(rt).tenant_owners({agent_id}) if agent_id is not None else {}
    if agent_id is not None and agent_id not in owners:
        # A deleted agent and another tenant's read the same: the catalogue holds every tenant's.
        raise ValidationFailed(f"Unknown graph {graph_name}: no such agent.")
    if agent_id is not None and not me.is_key:
        # A person's thread with an agent is a chat, open to every role of the agent's team (chat.run).
        require_chat_use(me, team_id=owners[agent_id] or None)
    else:
        # A workflow thread, or a key's, is made to run: the run-start rule, in the team it is made in.
        require_runs_start(me, team_id=None, what=f"graph {graph_name}")
    key_pin = require_key_reaches(me, *graph_target(graph_name))
    if key_pin is not None and body.version not in (None, key_pin):
        raise Forbidden(f"This API key starts version {key_pin} of {graph_name} only.", code="key_target")
    store = graph_store(rt)
    # The per-key ledger belongs to the models service; until then the port admits every key (E12).
    refusal = await rt.keys.admit(f"user:{me.email}")
    if refusal is not None:
        raise TooManyRequests(refusal.reason, code="key_budget_exhausted")
    thread_id = new_id("gth")
    version: int | None = None
    digest: str | None = None
    if graph_name.startswith("agent:") and rt.catalog.agent(graph_name.removeprefix("agent:")) is None:
        # Its graph stays compiled while turns under way drain; no new thread starts on it.
        await refuse_new_turns(rt, graph_name.removeprefix("agent:"))
        raise ValidationFailed(f"Unknown graph {graph_name}: that agent is not live.", code="agent_not_published")
    if key_pin is not None and graph_name in rt.graphs:
        raise Forbidden(f"{graph_name} has no versions, so a key pinned to one cannot start it.", code="key_target")
    if graph_name not in rt.graphs:
        # A registry workflow starts on its pointer and refuses while paused or unpublished; other definitions start
        # on their latest version.
        pinned = await thread_pin(rt, graph_name)
        versions = await store.versions(graph_name)
        if not versions:
            names = sorted({*rt.graphs, "dispute_email"})
            raise ValidationFailed(f"Unknown graph {graph_name}. Graphs: {', '.join(names)}.")
        # A key's pin outranks the workflow's own pointer.
        wanted = key_pin or body.version or pinned
        chosen = next((v for v in versions if v.version == wanted), None) if wanted else versions[-1]
        if chosen is None:
            raise NotFound(f"{graph_name} version {body.version}")
        version, digest = chosen.version, chosen.digest
    if body.external_key is None:
        await store.create_thread(
            thread_id, graph_name, owned(body.metadata, me), me.team_id, now_iso(), version=version, digest=digest
        )
        await _set_budget(rt, thread_id, body.budget, None)
        await _agent_budget(rt, thread_id, graph_name)
        return ok(
            {"threadId": thread_id, "graph": graph_name, "version": version, "digest": digest, "created": True},
            status=201,
        )

    # Find-or-create by external key, one transaction. A paused deployment returns an existing case but opens none.
    default_budget: Json | None = None
    if body.deployment_id is not None:
        assert rt.channels is not None
        deployment = await rt.channels.deployment(body.deployment_id)
        if deployment is None:
            raise NotFound(f"Deployment {body.deployment_id}")
        default_budget = deployment.budget
        if deployment.paused:
            existing = await store.thread_by_key(body.external_key)
            if existing is None:
                raise Conflict(
                    f"Deployment {body.deployment_id} is paused; it opens no new cases.", code="deployment_paused"
                )
            return ok({"threadId": existing.id, "graph": existing.graph, "created": False})
    row, created = await store.open_thread(
        thread_id,
        graph_name,
        owned(body.metadata, me),
        me.team_id,
        now_iso(),
        external_key=body.external_key,
        deployment_id=body.deployment_id,
        version=version,
        digest=digest,
    )
    if created:
        await _set_budget(rt, row.id, body.budget, default_budget)
        await _agent_budget(rt, row.id, graph_name)
    data = {"threadId": row.id, "graph": row.graph, "version": row.version, "created": created}
    return ok(data, status=201 if created else 200)


async def thread_for(rt: Runtime, me: Principal, thread_id: str) -> tuple[dict[str, Any], Any]:
    """The thread and its graph, not found for a caller who may not read it (`may_read_thread`: a scoped key outside
    its target, a teammate's chat), so the id reveals nothing."""
    row, graph = await _thread(rt, thread_id)
    if not may_read_thread(row, me):
        raise NotFound(f"Thread {thread_id}")
    return row, graph


@router.get("", name="list", tags=["threads"], response_model=Envelope[ListResult[ThreadView] | ThreadList])
async def list_threads(  # noqa: PLR0917 - FastAPI reads each query parameter from the signature
    request: Request,
    rt: Rt,
    me: Me,
    tx: Tx,
    q: ListQuery,
    graph: str | None = None,
    conversation: bool = False,
    recent: Annotated[int | None, Query(ge=0, le=20)] = None,
    test: bool = False,
) -> JSONResponse:
    """The threads the caller may read on the shared list contract, of one graph when `graph` is given: newest update
    first (`sortBy` updatedAt), then by id. Who reads which thread (`may_read_thread`) is decided in the
    list's SQL (`store.thread_list`), so the page and its total count only readable threads.
    `conversation=true` lists the caller's own conversations instead, hidden ones left out, as the chat list does:
    search over titles and questions; filters `state`, `agentId`, `kbIds`, `documentId` (the chats a document was
    opened beside, made in or changed in), `test`; `sortBy` title, createdAt, messageCount or lastMessageAt, pinned
    first by default; facets; and `recent` for the sidebar's one read (the pinned, then that many of the newest)."""
    if conversation:
        return await chat_routes.list_threads(
            request=request,
            rt=rt,
            me=me,
            _=tx,
            page=q.page,
            page_size=q.page_size,
            search=q.search,
            sort_by=q.sort_by,
            sort_order=request.query_params.get("sortOrder"),
            test=test,
            recent=recent,
        )
    del graph, recent, test  # read from `q.filters`; declared so the document and the SDKs name them
    listed = await threads_page(rt.db, q, thread_reader(me))
    return ok({**listed, "data": [thread_view(dict(r), me) for r in listed["data"]]})


async def _worded_failure(rt: Runtime, values: Json) -> Json:
    """A refused call's `tool_error` with `action`, the call in words (describe_call's label), so no page words a tool
    itself."""
    failure = json_object(values.get("tool_error"))
    if not failure.get("tool"):
        return values
    # The input the refused call carried, when a decision chose it.
    decision = an_object(values.get("decision") or {}, "the step's decision")
    call = an_object(decision.get("call") or {}, "the decided call")
    given = call.get("input") if call.get("tool") == failure["tool"] else None
    told = await describe_call(rt, {"tool": failure["tool"], "input": given or {}}, currency=None, money_key=None)
    worded: Json = failure | {"action": str(told["label"])}
    return {**values, "tool_error": worded}


@router.get("/{thread_id}/state", name="state", tags=["threads"], response_model=Envelope[ThreadState])
async def thread_state(rt: Rt, me: Me, thread_id: str) -> JSONResponse:
    """One transaction for the thread, its checkpoint, timers and usage. The tool directory is asked after it, with
    nothing open, for the wording of a refused call and of a step's options; a step with options then reads its
    workflow version in a second."""
    async with isolation.request_transaction():
        row, graph = await thread_for(rt, me, thread_id)
        snap = await graph.aget_state(_config(thread_id))
        pending = _pending(snap)
        sla = await sla_view(rt, thread_id)
        cost = totals_view(await rt.usage.totals(thread_id)) if rt.usage else None
        budget = budget_view(await rt.usage.budget(thread_id)) if rt.usage else None
    values = with_children(snap.values or {}, row["meta"] or {})
    if values.get("tool_error") or pending:
        await operations(rt)
    interrupt = None
    if pending:
        async with isolation.request_transaction():
            interrupt = await hitl_facade.interrupt_view(rt, row, pending[0])
    # What the paused step holds is a task's data: real only to who may decide it, as its task page shows it.
    team, asker = row.get("team_id"), hitl_facade.asker_of(row, pending[0].get("payload")) if pending else None
    # Masked once encoded: a checkpoint can hold values that are not JSON, which the walk passes through as they are.
    shown_values = hitl_facade.as_seen_in(me, team, jsonable_encoder(await _worded_failure(rt, values)), asker=asker)
    interrupt = hitl_facade.as_seen_in(me, team, jsonable_encoder(interrupt), asker=asker)
    return ok(
        {
            "threadId": thread_id,
            "graph": row["graph"],
            "version": row["version"],
            "digest": row["digest"],
            "status": row["status"],
            "values": seen_by(me, shown_values),
            "next": list(snap.next),
            "interrupt": interrupt,
            "sla": sla,
            "cost": cost,
            "budget": budget,
        }
    )


def _frame(event: Json) -> dict[str, str]:
    return {"data": json.dumps(jsonable_encoder(event), ensure_ascii=False)}


async def _require_turn(rt: Runtime, me: Principal, row: Json) -> None:
    """Who may start a turn on the thread, and so stop one: on an agent's thread `require_agent_turn`, on any other
    `runs.start` in the thread's team."""
    team = str(row["team_id"] or "") or None
    what, graph = f"thread {row['id']}", str(row["graph"])
    if graph.startswith("agent:"):
        require_agent_turn(
            me,
            team_id=team,
            agent_team_id=await agent_team(rt, graph.removeprefix("agent:")),
            owner=str(an_object(row["meta"] or {}, "thread meta").get("ownerEmail") or ""),
            what=what,
        )
    else:
        require_runs_start(me, team_id=team, what=what)


@router.post("/{thread_id}/runs/stream", response_model=None, responses=SSE_RESPONSE)
async def stream_run(rt: Rt, me: Me, thread_id: str, body: RunInput) -> EventSourceResponse:
    """A run of the thread, streamed as it goes. No request transaction: the run calls models and tools while it
    streams, and each step's store call (the run's journal, the lease, the thread's status) commits on its own so a
    frame sent is a frame kept even if the stream breaks."""
    if sum(x is not None for x in (body.input, body.message, body.resume)) != 1:
        raise ValidationFailed("Send exactly one of input, message or resume.")
    if (conversation := await chat_row(rt, thread_id, None)) is not None:
        return event_stream(await _conversation_run(rt, me, conversation, body))
    store = graph_store(rt)
    row, graph = await thread_for(rt, me, thread_id)
    if body.message is not None:
        raise Unprocessable("This thread is not a conversation; start its run with input.", code="not_a_conversation")
    run_id = body.run_id or new_id("run")

    existing = await store.run(run_id)
    if existing is not None:
        if existing.thread_id != thread_id or existing.status == "running":
            raise Conflict("That run id is already in use.", code="run_active")
        replay = existing.events

        async def replayed() -> AsyncIterator[dict[str, str]]:
            # A waiting step's payload in a replayed frame is a task's data, as the run's events show it.
            for e in replay:
                yield _frame(seen_by(me, hitl_facade.event_as_seen_in(me, row, e)))

        return event_stream(replayed())

    snap = await graph.aget_state(_config(thread_id))
    waiting = _pending(snap)
    if body.resume is not None:
        if not waiting:
            raise Conflict("This thread is not waiting for a decision.", code="run_not_waiting")
        payload = waiting[0]["payload"]
        if isinstance(payload, dict) and payload.get("kind") in REVIEW_KINDS:  # pyright: ignore[reportUnknownMemberType]
            # A review policy owns this step: the decision is recorded, checked (requester, step-up, approvers) and
            # resumed by POST /reviews/{id}/decision, so a resume here would skip all three.
            raise Conflict(
                "This step is decided in Reviews: POST /reviews/{threadId}/decision.", code="resume_via_review"
            )
        # A spent budget follows the chat's rules on every thread: owner or admin, caps only up from spent
        # (chat_budget.run_api_answer); a conversation answers its own in _conversation_run.
        budget_pause = json_object(waiting[0]["payload"]).get("kind") == "budget_exhausted"
        answered = (
            await run_api_answer(
                rt, me, row, json_object(waiting[0]["payload"]), body.resume.model_dump(mode="json", exclude_none=True)
            )
            if budget_pause
            else None
        )
        # Any other paused step is a decision, checked as Reviews checks one (hitl_facade.check_thread_decider): a
        # reviewer or admin of the thread's team, never a key. Review steps go to Reviews and a chat's budget to its
        # budget route above, each with its own rule.
        if answered is None:
            await hitl_facade.check_thread_decider(
                rt, me, {**row, "team_id": row["team_id"] or me.team_id}, json_object(waiting[0]["payload"]), []
            )
        if (
            body.resume.decision == "approved" and isinstance(payload, dict) and payload.get("step_up")  # pyright: ignore[reportUnknownMemberType]
        ):
            require_step_up(rt, me.email, body.resume.step_up_token)
        if (
            rt.gateway
            and body.resume.decision == "approved"
            and isinstance(payload, dict)
            and payload.get("call")  # pyright: ignore[reportUnknownMemberType]
            and not body.resume.approval_token
        ):
            # Checked here, before the graph runs: an approved decision without its token would let the review node
            # finish and leave the thread retrying a call the gateway will always refuse.
            raise Unprocessable(
                "This approval needs its token: POST /v1/threads/{id}/approvals first, then resume with approvalToken.",
                code="approval_token_required",
            )
        # JSON mode: a budget's Decimal cap travels as a string through the checkpointed resume value.
        resume = answered or body.resume.model_dump(mode="json", exclude_none=True)
        graph_input: Any = Command(resume=resume)
        journal_input: Json = {"resume": resume}
    else:
        if waiting:
            raise Conflict("This thread is waiting for a decision; resume it instead.", code="run_waiting")
        await _require_turn(rt, me, row)
        graph_input = body.input
        graph_name = str(row["graph"])
        if is_agent_graph(graph_name):
            given = json_object(cast(object, body.input))
            check_input(graph_name, given)
            if graph_name.startswith("agent:"):
                agent_id = graph_name.removeprefix("agent:")
            else:
                # The caller names the agent; a later message that names none goes to the one the thread has.
                agent_id = str(given.get("agent_id") or cast(Json, snap.values or {}).get("agent_id") or "")
            if agent_id:
                # Another tenant's id is NotFound, since the catalogue holds every tenant's agents.
                require_agent_reach(me, agent_team_id=await agent_team(rt, agent_id), what=f"agent {agent_id}")
                # A paused agent takes no new turn; a turn already under way finishes.
                await refuse_new_turns(rt, agent_id)
                # The thread's budget is the agent's caps, or the caller's where lower, from its first turn on.
                if (agent := await live_agent(rt, agent_id)) is not None:
                    await cap_at_agent(rt, thread_id, agent)
            graph_input = turn_input(graph_name, given, person=person_email(me))
        journal_input = {"input": graph_input}
    require_graphs(rt)
    assert rt.leases is not None
    try:
        generation = await rt.leases.acquire(thread_id, run_id)
    except LeaseHeldError as e:
        age = e.held.age
        raise Conflict(
            f"A run is already active on this thread (held by {e.held.owner} for {age:.1f}s).",
            code="run_active",
            details={"owner": e.held.owner, "runId": e.held.run_id, "ageSeconds": round(age, 1)},
        ) from e
    kind = "resume" if body.resume else "input"
    if kind == "input":
        # Kept on the thread, so the turn acts for its sender when a review, a timer or a restart goes on with it.
        # Written under the lease and before the run, so no recovery finds the run with the sender before.
        asked: Json = {"askedBy": person_email(me)}
        await store.merge_meta(thread_id, asked, lock=True, generation=generation)
        row = {**row, "meta": {**an_object(row["meta"] or {}, "thread meta"), **asked}}
    if not await store.start_run(run_id, thread_id, kind, now_iso(), journal_input, generation=generation):
        await rt.leases.release(thread_id, run_id)
        raise Conflict("That run id is already in use.", code="run_active")
    await store.set_thread_status(thread_id, "busy", now_iso(), generation=generation)

    # Who answers a pause lends the turn no rights: it goes on for whoever sent it, themselves or not.
    asker = asker_of_thread(row)
    own = kind == "input" or (asker is not None and asker.email == person_email(me))

    async def stream() -> AsyncIterator[dict[str, str]]:
        with acting_for(me) if own else nullcontext():
            async for e in execute(rt, row, graph, graph_input=graph_input, run_id=run_id, kind=kind):
                yield _frame(e)

    return event_stream(stream())


async def _conversation_run(
    rt: Runtime, me: Principal, row: StoredThread, body: RunInput
) -> AsyncIterator[dict[str, str]]:
    """A conversation's run: a message, or a resume that answers its spent budget (continue, or raise with caps).
    Anything else a conversation waits on is an approval, decided in Reviews."""
    if body.input is not None:
        raise Conflict("A conversation takes a message, not input.", code="chat_needs_message")
    budget: BudgetAnswer | None = None
    if body.resume is not None:
        _, graph = await _thread(rt, row.id)
        waiting = _pending(await graph.aget_state(_config(row.id)))
        if not waiting:
            raise Conflict("This conversation is not paused on its budget.", code="not_paused")
        if json_object(waiting[0]["payload"]).get("kind") != "budget_exhausted":
            raise Conflict(
                "This step is decided in Reviews: POST /reviews/{threadId}/decision.", code="resume_via_review"
            )
        if body.resume.decision == "rejected":
            raise Unprocessable("A spent budget is continued or raised; the conversation stays paused.")
        caps = body.resume.budget
        budget = BudgetAnswer(
            action="raise" if caps is not None and (caps.max_calls or caps.max_cost) else "continue",
            max_calls=caps.max_calls if caps else None,
            max_cost=caps.max_cost if caps else None,
            pause_id=body.resume.pause_id,
        )
    message = SendInput.model_validate(body.message.model_dump()) if body.message is not None else None
    return await conversation_turn(rt, me, row, message, budget=budget, run_id=body.run_id)


@router.post(
    "/{thread_id}/runs/{run_id}/cancel", name="cancel_run", tags=["threads"], response_model=Envelope[RunStopping]
)
async def cancel_run(rt: Rt, me: Me, thread_id: str, run_id: str) -> JSONResponse:
    """Stops the thread's run while it runs, from any process: the run's turn makes no further model call, starts no
    further tool, and ends with stop reason `cancelled` (api/turn_stop.py). Who may start a turn on the thread may stop
    it, on a chat who may send it a message; a caller who cannot read the thread gets 404. A run that ended or paused is
    refused (409 run_finished); a second stop of a run still stopping answers as the first did.
    No request transaction: the flag is written through the store's own, as a routing request is."""
    row, _ = await thread_for(rt, me, thread_id)
    store = graph_store(rt)
    run = await store.run(run_id)
    if run is None or run.thread_id != thread_id:
        raise NotFound(f"Run {run_id}")
    if row["graph"] == CHAT_GRAPH:
        # A chat reply is stopped by who may send its next message: the thread's owner (`thread_for`), under the
        # chat's own reply check.
        await chat_routes.require_reply_use(rt, me, an_object(row["meta"] or {}, "thread meta"), row["team_id"])
    else:
        await _require_turn(rt, me, row)
    if run.status != "running":
        raise Conflict(f"Run {run_id} has already ended ({run.status}).", code="run_finished")
    # A run that died is stored as running until its lease is taken over. While it holds the lease, lapsed or not, the
    # run that recovers it is stopped by this flag; once another run took the lease, nothing reads it.
    if rt.leases is not None and ((held := await rt.leases.held(thread_id)) is None or held.run_id != run_id):
        raise Conflict(f"Run {run_id} has already ended.", code="run_finished")
    if stop_of(await store.meta(thread_id), run_id) is None:
        await request_stop(store, thread_id, run_id, me.email)
    return ok({"threadId": thread_id, "runId": run_id, "status": "stopping"})


@router.get("/{thread_id}/runs", name="runs", tags=["threads"], response_model=Envelope[list[RunJournalEntry]])
async def thread_runs(rt: Rt, me: Me, _: Tx, thread_id: str) -> JSONResponse:
    """The thread's run journal: each run's kind (input, resume, recovery), status and node sequence."""
    await thread_for(rt, me, thread_id)
    rows = await _store(rt).runs(thread_id)
    by_run = await rt.usage.totals_by_run(thread_id) if rt.usage else {}
    return ok(
        [
            {
                "runId": r.id,
                "kind": r.kind,
                "status": r.status,
                "createdAt": r.created_at,
                "finishedAt": r.finished_at,
                "nodes": [e["node"] for e in r.events if e.get("event") == "node_start"],
                "owner": next(
                    (an_object(e["data"], "run data").get("owner") for e in r.events if e.get("event") == "run_start"),
                    None,
                ),
                "generation": next(
                    (
                        an_object(e["data"], "run data").get("generation")
                        for e in r.events
                        if e.get("event") == "run_start"
                    ),
                    None,
                ),
                # Set by the sweeper for a run whose process died: owner, nodes it was running, generation.
                "crashed": next((e["data"] for e in r.events if e.get("event") == "crashed"), None),
                "cost": totals_view(by_run[r.id]) if r.id in by_run else None,
            }
            for r in rows
        ]
    )


@router.post("/{thread_id}/migrate", response_model=Envelope[Migrated])
async def migrate(rt: Rt, me: Me, thread_id: str, body: MigrateInput) -> JSONResponse:
    """Moves a paused thread to another version of its workflow. Allowed only while it waits on an interrupt, and only
    when every node it is waiting in exists under the same name in the target, so the resume lands on a real node.
    Choosing the version a run continues on is a builder's step: a builder or admin of the thread's team.
    No request transaction: the thread's checkpoint is read through the checkpointer, which keeps its own."""
    row, graph = await _thread(rt, thread_id)
    require_builder(
        me,
        area="workflows",
        team_id=row["team_id"] or me.team_id,
        action="migrate",
        what=f"thread {thread_id}",
    )
    if row["graph"] in rt.graphs:
        raise ValidationFailed(f"{row['graph']} is a code graph with no versions to migrate between.")
    snap = await graph.aget_state(_config(thread_id))
    if not _pending(snap):
        raise Conflict("Only a thread waiting on a decision can be migrated.", code="not_waiting")
    target = await _definition(rt, row["graph"], body.to_version)
    missing = [n for n in snap.next if target.node(n) is None]
    if missing:
        raise Conflict(
            f"Version {body.to_version} has no node named {', '.join(missing)}, where this thread is waiting.",
            code="node_missing",
        )
    await _store(rt).pin(thread_id, target.version, target.digest(), now_iso())
    return ok(
        {
            "threadId": thread_id,
            "fromVersion": row["version"],
            "toVersion": target.version,
            "waitingAt": list(snap.next),
        }
    )


versions_router = APIRouter(prefix="/v1/graphs", dependencies=[Depends(principal)])


@versions_router.get("/{name}/versions", response_model=Envelope[list[GraphVersion]])
async def list_versions(rt: Rt, _: Tx, name: str) -> JSONResponse:
    """The graph's stored versions, oldest first."""
    return ok(
        [
            {"name": v.name, "version": v.version, "digest": v.digest, "createdAt": v.created_at}
            for v in await _store(rt).versions(name)
        ]
    )


@versions_router.post("/{name}/versions", response_model=Envelope[GraphPublished], status_code=201)
async def publish_version(rt: Rt, me: Me, name: str, body: PublishInput) -> JSONResponse:
    """Stores the definition as the graph's next version and points new threads at it, with no review. A builder or
    admin of the team that owns the graph's registry workflow publishes (the acting team for a graph the registry does
    not hold). A registry workflow goes live through its review (POST /v1/workflows/{id}/publish-requests), so outside
    the team's publish policy this route refuses one with 409 `review_required`. No request transaction: the
    publish policy is read from platform-service between its reads and its write."""
    held = await registry_held(rt, name)
    if held is None:
        require_builder(me, area="workflows", team_id=me.team_id, action="publish", what=f"graph {name}")
    else:
        require_builder(
            me,
            area="workflows",
            team_id=held.team_id,
            action="publish",
            what=f"workflow {name}",
        )
        latest = await _store(rt).versions(name)
        live = latest[-1].definition if latest else None
        decision = await decide(rt, area="workflows", team_id=held.team_id, old=live, new=body.definition)
        if decision.review_required:
            raise Conflict(
                f"{name} is a registry workflow; ask to publish it at /v1/workflows/{name}/publish-requests.",
                code="review_required",
            )
    try:
        d = WorkflowDefinition.model_validate({**body.definition, "name": name, "version": 0})
        validate(d)
    except (ValueError, InvalidDefinitionError) as e:
        raise ValidationFailed(f"Invalid workflow definition: {e}") from e
    version = await _store(rt).publish(name, d.model_dump(mode="json"), d.digest(), now_iso())
    # This route publishes without a review, and its callers expect the next thread to start on what it published.
    await move_pointer(rt, name, version, by=me.actor)
    return ok({"name": name, "version": version, "digest": d.digest()}, status=201)


# Thread metadata the server writes and later trusts: who started it, its budget allotment, its chat and widget
# state, its child-run links, the agent that asked it with its chain record, its routing flag, and the writes it
# allowed. A caller's copy of any of these is dropped, never stored.
SERVER_META = frozenset(
    {
        "startedBy",
        TOOLS_ALLOWED,
        "askedBy",
        "agentId",
        "agentName",
        "agentVersion",
        "archived",
        "attachments",
        "budget",
        "budgetAllotment",
        "calledBy",
        "calledByName",
        "chain",
        "channel",
        "chat",
        "children",
        "deploymentId",
        KIND,
        "hidden",
        "kbIds",
        "kbNames",
        "lastMessageAt",
        "messageCount",
        "overrides",
        "owner",
        "ownerEmail",
        "parentRunId",
        "parentThreadId",
        "pinned",
        "preview",
        "routeToPeople",
        "title",
    }
)


def owned(metadata: Json | None, me: Principal) -> Json:
    """The caller's metadata without the keys the server owns, plus the starter the server records."""
    kept = {k: v for k, v in (metadata or {}).items() if k not in SERVER_META}
    # `startedBy` is `key:<id>` for a key, which the Channels list counts its traffic by.
    return kept | {"ownerEmail": me.email, "startedBy": started_by(me)}


async def _agent_budget(rt: Runtime, thread_id: str, graph: str) -> None:
    """An agent's own thread takes the agent's caps when it is made, or the caller's where lower; the shared wrapper
    learns its agent from the first input and takes them then."""
    if graph.startswith("agent:") and (agent := await live_agent(rt, graph.removeprefix("agent:"))) is not None:
        await cap_at_agent(rt, thread_id, agent)


async def _set_budget(rt: Runtime, thread_id: str, given: BudgetInput | None, default: Json | None) -> None:
    if rt.usage is None:
        return
    raw = given.model_dump(exclude_none=True) if given is not None else default
    if raw:
        await rt.usage.set_budget(thread_id, budget_from(raw))
