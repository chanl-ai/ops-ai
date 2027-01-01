"""A conversation's reply on the thread stream: each chat frame is a row of the thread's event log, typed
`chat.<type>` with the frame as written, before it is sent as a `{event, runId, seq, data}` envelope carrying that
row's seq. A live reply, a reconnect (`after` a seq) and a repeated run id all read the same rows, so a dropped
stream resumes without losing or repeating a frame. The log holds the frame as written; what a reader may see (an
approval card's values, whether they may decide it, the reply as the thread read draws it) is applied as it is sent.

On SQLite (tests and local runs) a run's frames are logged and sent when the run ends, as `runs.execute` writes
its own events then: a write from the stream's side would interleave with a node's writes on the one connection.
A frame whose log write fails ends the stream with that error: a frame not in the log is never sent."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from typing import cast

from pydantic import TypeAdapter

from ops_access.check import DEFAULT as ACCESS
from ops_contracts.chat import (
    ApprovalWidget,
    ChatStreamEvent,
    CitationsEvent,
    DoneEvent,
    ErrorEvent,
    PartEvent,
    StartEvent,
    ToolEndEvent,
    ToolStartEvent,
    WidgetEvent,
)
from ops_contracts.errors import run_error
from ops_contracts.skill_run import hands_to_agent
from ops_contracts.thread_events import ChatEvent
from ops_service_kit.http import Json
from ops_service_kit.ids import now_iso
from ops_service_kit.narrow import json_object

from ..store.events import EventLog, EventOut
from ..store.graphs import StoredThread
from . import hitl_facade, plan_waits
from .auth import Principal, caller_of
from .chat_threads import (
    AssistantBuilder,
    MessageDraft,
    assistant_id,
    decisions_of,
    left_running,
    may_open_document,
    messages_of,
    seen_by,
    stamped_for,
)
from .deps import Runtime
from .event_log import designed_type
from .helper_change import without_values
from .memory import person_of
from .ops_tools import fill_cards
from .review_text import tool_titles
from .runs import graph_store

PREFIX = "chat."
ENDS = ("chat.done", "chat.error")
TEXT, REPLACE = "chat.text", "chat.replace"
POLL_SECONDS = 0.25
# A reply's last frames are logged after its run has ended; a follower waits this many polls for them.
_GRACE_POLLS = 8
_FRAME = TypeAdapter[ChatStreamEvent](ChatEvent)


def deferred(rt: Runtime) -> bool:
    return graph_store(rt).engine.dialect.name == "sqlite"


async def log_frame(rt: Runtime, row: StoredThread, run_id: str, frame: ChatStreamEvent) -> EventOut:
    return await EventLog(graph_store(rt).engine).append(
        thread_id=row.id,
        team_id=row.team_id,
        run_id=run_id,
        type_=f"{PREFIX}{frame.type}",
        data=frame.model_dump(mode="json", by_alias=True),
    )


async def as_read(rt: Runtime, me: Principal, row: StoredThread, messages: list[MessageDraft]) -> list[MessageDraft]:
    """A conversation's messages as `me` reads them: who may decide each open approval, its values as its task shows
    them to the reader, whom each approval and plan step waits for, and Ops cards drawn from their records now. The
    thread read and a streamed reply's last frame both answer through it, so the two never differ."""
    for m in messages:
        if any(isinstance(w, ApprovalWidget) and w.state in ("pending", "awaiting_second") for w in m.widgets or []):
            may = await hitl_facade.can_decide(rt, me, row.id)
            m.widgets = [
                w.model_copy(update={"can_decide": may})
                if isinstance(w, ApprovalWidget) and w.state in ("pending", "awaiting_second")
                else w
                for w in m.widgets or []
            ]
    messages = [seen_by(me, hitl_facade.message_as_seen_by(me, m, row.team_id)) for m in messages]
    messages = [
        await plan_waits.message_as_seen_by(rt, me, row, m, later=messages[i + 1 :]) for i, m in enumerate(messages)
    ]
    await fill_cards(rt, me, messages)
    return messages


async def read_messages(rt: Runtime, me: Principal, row: StoredThread) -> list[MessageDraft]:
    """The conversation's messages exactly as its thread read answers them to `me`."""
    audit = ACCESS.may(caller_of(me), "audit", "view", team=me.team_id)
    messages = (await messages_of(rt, [row.id], audit=audit, reader=person_of(me), me=me))[row.id]
    return await as_read(rt, me, row, messages)


async def draw_helper_step(rt: Runtime, builder: AssistantBuilder, event: Json) -> None:
    """Before `event` is applied: a pause on a helper agent brought up to the helper's change, so the card and the line
    above it say that change. The frame is logged for every reader, so it holds none of the change's values."""
    interrupt = json_object(event.get("data")) if designed_type(event) == "waiting_review" else {}
    if hitl_facade.nested_thread(interrupt) is not None:
        builder.drawn[str(interrupt.get("id"))] = without_values(await hitl_facade.drawn_step(rt, interrupt))


async def seen(rt: Runtime, me: Principal, row: StoredThread, frame: ChatStreamEvent) -> ChatStreamEvent:
    """`frame` as `me` may see it."""
    if isinstance(frame, WidgetEvent) and isinstance(frame.widget, ApprovalWidget):
        card = frame.widget
        if hands_to_agent(card.tool):
            # Logged without the values of the helper's change: this reader's card is the thread read's.
            read = [w for m in await read_messages(rt, me, row) for w in m.widgets or [] if w.id == card.id]
            if read:
                return frame.model_copy(update={"widget": read[-1]})
        if card.state in ("pending", "awaiting_second"):
            card = card.model_copy(update={"can_decide": await hitl_facade.can_decide(rt, me, row.id)})
            card = await plan_waits.card_as_seen_by(rt, me, row, card)
        return frame.model_copy(update={"widget": hitl_facade.card_as_seen_by(me, card, row.team_id)})
    if isinstance(frame, ToolStartEvent | ToolEndEvent):
        return frame.model_copy(update={"call": seen_by(me, frame.call)})
    if isinstance(frame, PartEvent):
        return frame.model_copy(update={"part": await plan_waits.part_as_seen_by(rt, me, row, frame.part)})
    if isinstance(frame, DoneEvent):
        read = next((m for m in await read_messages(rt, me, row) if m.id == frame.message.id), None)
        message = read or await plan_waits.message_as_seen_by(
            rt, me, row, seen_by(me, hitl_facade.message_as_seen_by(me, frame.message, row.team_id))
        )
        return frame.model_copy(update={"message": message})
    if isinstance(frame, ErrorEvent):
        partial = await plan_waits.message_as_seen_by(
            rt, me, row, seen_by(me, hitl_facade.message_as_seen_by(me, frame.partial, row.team_id))
        )
        if partial.citations:
            partial = partial.model_copy(update={"citations": stamped_for(partial.citations, may_open_document(me))})
        return frame.model_copy(update={"partial": partial})
    if isinstance(frame, CitationsEvent):
        # Logged without a reader, so whether a citation opens is this reader's, as the thread read stamps it.
        return frame.model_copy(update={"citations": stamped_for(frame.citations, may_open_document(me))})
    return frame


async def envelope(
    rt: Runtime, me: Principal, row: StoredThread, run_id: str, *, seq: int, frame: ChatStreamEvent
) -> dict[str, str]:
    shown = await seen(rt, me, row, frame)
    data: Json = {
        "event": f"{PREFIX}{frame.type}",
        "runId": run_id,
        "seq": seq,
        "data": shown.model_dump(mode="json", by_alias=True),
    }
    return {"id": str(seq), "data": json.dumps(data, ensure_ascii=False)}


async def logged(
    rt: Runtime, me: Principal, row: StoredThread, run_id: str, frames: AsyncIterator[ChatStreamEvent]
) -> AsyncGenerator[dict[str, str]]:
    """`frames` logged, then sent as envelopes; on SQLite all at the end."""
    held: list[ChatStreamEvent] | None = [] if deferred(rt) else None
    async for frame in frames:
        if held is not None:
            held.append(frame)
            continue
        e = await log_frame(rt, row, run_id, frame)
        yield await envelope(rt, me, row, run_id, seq=e.seq, frame=frame)
    for frame in held or []:
        e = await log_frame(rt, row, run_id, frame)
        yield await envelope(rt, me, row, run_id, seq=e.seq, frame=frame)


def _frame_of(e: EventOut) -> ChatStreamEvent:
    return _FRAME.validate_python(e.data)


async def follow(
    rt: Runtime, me: Principal, row: StoredThread, run_id: str, after: int, *, live: bool = True
) -> AsyncGenerator[dict[str, str]]:
    """The run's frames with a seq above `after`, as envelopes, without the text and the earlier `replace`s that the
    last `replace` logged took back. Ends at the reply's done or error frame; a run that ended without one (its process
    died) ends after a short wait for its last frames, stored as running still or not."""
    store, cursor, quiet = graph_store(rt), after, 0
    while True:
        batch = await EventLog(store.engine).run_events(row.id, run_id, cursor)
        # The read holds every event logged so far, so its last `replace` is the run's last one.
        replaced = max((e.seq for e in batch if e.type == REPLACE), default=0)
        for e in batch:
            cursor = e.seq
            if not e.type.startswith(PREFIX) or (e.type in (TEXT, REPLACE) and e.seq < replaced):
                continue
            yield await envelope(rt, me, row, run_id, seq=e.seq, frame=_frame_of(e))
            if e.type in ENDS:
                return
        if not live:
            return
        run = await store.run(run_id)
        if run is None:
            return
        written = bool(batch) or (run.status == "running" and not await left_running(rt, row.id, run_id))
        quiet = 0 if written else quiet + 1
        if quiet > _GRACE_POLLS:
            return
        await asyncio.sleep(POLL_SECONDS)


async def resume_frames(rt: Runtime, thread_id: str, run_id: str, events: AsyncIterator[Json]) -> AsyncIterator[Json]:
    """`events`, a resume run of a conversation (an approval decided, a spent budget answered), passed on as they are,
    with the reply they write logged as chat frames, as the thread read draws that run's message."""
    store = graph_store(rt)
    row = await store.thread_row(thread_id)
    assert row is not None
    message = MessageDraft(id=assistant_id(run_id), role="assistant", content="", at=now_iso())
    builder = AssistantBuilder(
        rt.catalog,
        message,
        # No approvals: a card this run draws is a new asking, which has none yet.
        await decisions_of(rt, thread_id),
        titles=await tool_titles(rt),
        think_alias=rt.settings.think_harder_alias,
    )
    frames: list[ChatStreamEvent] = [StartEvent(user_message=None, message_id=message.id, run_id=run_id)]
    cards: list[ChatStreamEvent] = []
    held = deferred(rt)

    async def keep(batch: Sequence[ChatStreamEvent]) -> None:
        for frame in batch:
            await log_frame(rt, row, run_id, frame)

    if not held:
        await keep(frames)
        frames = []
    async for e in events:
        await draw_helper_step(rt, builder, e)
        for out in builder.apply_run_event(e):
            w = getattr(out, "widget", None)
            if isinstance(w, ApprovalWidget) and w.state in ("pending", "awaiting_second"):
                cards.append(out)
            elif held:
                frames.append(out)
            else:
                await keep([out])
        yield e
    end: ChatStreamEvent
    if message.error:
        err = run_error(message.error_code or "internal_error", message.error)
        said = message.error if message.error_code else err.user_message
        end = ErrorEvent(message=said, partial=message, code=err.code, kind=err.kind, retryable=err.retryable)
    else:
        end = DoneEvent(message=message, modes=builder.modes)
    await keep([*frames, *cards, end])


def is_conversation(row: Json) -> bool:
    return bool(cast(Json, row.get("meta") or {}).get("chat"))
