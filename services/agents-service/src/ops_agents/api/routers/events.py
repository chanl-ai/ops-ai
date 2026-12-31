"""Reading the thread event log: re-attach to one run from a cursor, and the team's stream of thread lifecycle events.

Both are SSE. With `follow` (the default) they keep polling the log, the run stream until the run has ended and the
team stream until the client disconnects. `follow=false` returns what is stored and closes, which is what an
in-process test can read (the ASGI test transport buffers a stream until it ends).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Annotated, TypeAlias

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sse_starlette import EventSourceResponse

from ops_contracts.loops import RunTrace, StepKind
from ops_identity.fastapi import Tx
from ops_service_kit.errors import NotFound
from ops_service_kit.http import Envelope, Json
from ops_service_kit.narrow import json_object

from ...store.events import EventLog
from .. import ai_steps_gate, chat_frames, hitl_facade
from ..auth import Principal, principal
from ..chat_threads import may_read_run_steps, may_read_thread, reply_usage, seen_by
from ..deps import Runtime, runtime
from ..envelope import ok
from ..run_trace import trace_of
from ..runs import graph_store
from ..schemas import SSE_RESPONSE
from ..sse import event_stream

router = APIRouter(dependencies=[Depends(principal)])
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040

POLL_SECONDS = 0.25


async def run_frames(
    rt: Runtime, me: Principal, thread: Json, run_id: str, after: int, *, follow: bool
) -> AsyncGenerator[dict[str, str]]:
    thread_id = str(thread["id"])
    store = graph_store(rt)
    cursor = after
    while True:
        batch = await EventLog(store.engine).run_events(thread_id, run_id, cursor)
        for e in batch:
            cursor = e.seq
            yield {
                "id": str(e.seq),
                "event": e.type,
                "data": json.dumps(seen_by(me, hitl_facade.event_as_seen_in(me, thread, e.wire())), ensure_ascii=False),
            }
        if not follow:
            return
        # Ends when the run has, not at the first terminal type: the paused node's own end event follows `waiting`.
        run = await store.run(run_id)
        if not batch and (run is None or run.status != "running"):
            return
        await asyncio.sleep(POLL_SECONDS)


async def team_frames(
    rt: Runtime, me: Principal, team_id: str, after: int, *, follow: bool
) -> AsyncGenerator[dict[str, str]]:
    """The team's lifecycle events of the threads the caller may read (`may_read_thread`): a teammate's chat moving
    through its states is left out, so the stream does not name it."""
    store = graph_store(rt)
    cursor = after
    # Each thread's answer is kept for the stream: who may read a thread does not change while it is followed.
    readable: dict[str, bool] = {}
    while True:
        batch = await EventLog(store.engine).team_events(team_id, cursor)
        # The batch's threads not yet seen, and those with a waiting step, whose sender may be another by now, read in
        # one statement; a thread the store does not return is not readable.
        asking = {e.thread_id for e in batch if "payload" in json_object(e.data)}
        read = sorted({e.thread_id for e in batch} - readable.keys() | asking)
        found = {t.id: t.model_dump() for t in await store.threads_named(read)}
        readable |= {tid: tid in found and may_read_thread(found[tid], me) for tid in read}
        for e in batch:
            cursor = position = e.position
            thread_id = e.thread_id
            if not readable[thread_id]:
                continue
            wire = seen_by(me, hitl_facade.event_as_seen_in(me, found.get(thread_id, {}), e.wire()))
            yield {"id": str(position), "event": f"thread.{e.type}", "data": json.dumps(wire, ensure_ascii=False)}
        if not follow:
            return
        if not batch:
            await asyncio.sleep(POLL_SECONDS)


@router.get("/v1/threads/{thread_id}/runs/{run_id}/events", response_model=None, responses=SSE_RESPONSE)
async def reattach(
    rt: Rt, me: Me, thread_id: str, run_id: str, *, after: int = 0, follow: bool = True
) -> EventSourceResponse:
    """The run's events with `seq` above `after`, in the designed shape (a conversation's, its chat frames); the SSE
    `id` is the seq to resume from. Not
    found for a run of a thread the caller may not read (`may_read_thread`). No request transaction: a run's stream
    holds none while it streams, and each poll reads the log afresh as the worker writes it."""
    store = graph_store(rt)
    thread = await store.thread_row(thread_id)
    run = await store.run(run_id)
    if thread is None or not may_read_thread(thread.model_dump(), me) or run is None or run.thread_id != thread_id:
        raise NotFound("Run")
    if json_object(thread.meta).get("chat"):
        # A conversation's run is its reply: the chat frames it logged, as the stream that started it sent them.
        frames = chat_frames.follow(rt, me, thread, run_id, after, live=follow)
        return event_stream(frames)
    return event_stream(run_frames(rt, me, thread.model_dump(), run_id, after, follow=follow))


@router.get("/v1/threads/{thread_id}/runs/{run_id}/trace", response_model=Envelope[RunTrace])
async def run_trace(
    rt: Rt, me: Me, _: Tx, thread_id: str, run_id: str, kind: Annotated[StepKind | None, Query()] = None
) -> JSONResponse:
    """The run's steps read back from its event log: modes, plans, tool calls, pauses and each turn's model, in order,
    or only the steps of `kind`. The header names the loop, the agent version, what the run spent (the reply's own
    figures) and the conversation's budget. Tool input and output are masked when the agent masks personal data. Not
    found for a run of a thread the caller may not read, and for a helper's run whose agent the caller may not view
    (`may_read_run_steps`). One request transaction: the run has ended or is read as it stood."""
    store = graph_store(rt)
    thread = await store.thread_row(thread_id)
    run = await store.run(run_id)
    if thread is None or not may_read_run_steps(thread.model_dump(), me) or run is None or run.thread_id != thread_id:
        raise NotFound("Run")
    events = await EventLog(store.engine).run_events(thread_id, run_id, 0)
    agent = json_object(thread.model_dump().get("meta")).get("agentId")
    trace = trace_of(
        thread_id, run_id, events, agent_id=str(agent) if agent else None, mask=ai_steps_gate.agent_masks(rt, thread)
    )
    if rt.usage is not None:
        trace.usage = reply_usage(run, (await rt.usage.totals_by_run(thread_id)).get(run_id))
    if kind is not None:
        trace.steps = [s for s in trace.steps if s.kind == kind]
    return ok(seen_by(me, trace).model_dump(mode="json", by_alias=True))


@router.get("/v1/events", response_model=None, responses=SSE_RESPONSE)
async def team_stream(rt: Rt, me: Me, after: int = 0, follow: bool = True) -> EventSourceResponse:
    """Thread lifecycle events for the caller's team: started, waiting, waiting_review, decided, finished, failed.
    The SSE `id` is the stream position to pass back as `after`. No request transaction: a stream holds none while it
    streams."""
    return event_stream(team_frames(rt, me, me.team_id, after, follow=follow))
