"""Readers for the thread stream's frames (`POST /v1/threads/{id}/runs/stream`), typed by the generated models.

Each Server-Sent Event carries one `{event, runId, seq, node?, data?}` envelope. `read_frame` returns the plan, mode
and hand-over envelopes as their generated types and every other event as an `UnknownFrame`, so a reader built before
the server added an event keeps reading the stream instead of raising.
"""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from dataclasses import dataclass
from typing import Any, cast

from ._generated.agents.models import HandoffFrame, ModeFrame, PlanFrame

TYPED = ("plan", "mode", "handoff")


@dataclass(frozen=True)
class UnknownFrame:
    """An event this SDK has no type for: its name, sequence number and the envelope as sent."""

    event: str
    seq: int | None
    raw: dict[str, Any]


Frame = PlanFrame | ModeFrame | HandoffFrame | UnknownFrame


def _envelope(item: Any) -> dict[str, Any]:
    """The envelope of one streamed item: the transports yield `{event, data}` with the envelope as `data`."""
    if isinstance(item, dict):
        inner = cast(dict[str, Any], item).get("data")
        if isinstance(inner, dict) and "seq" in inner and "event" in inner:
            return cast(dict[str, Any], inner)
        return cast(dict[str, Any], item)
    return {"event": "", "data": item}


def read_frame(item: Any) -> Frame:
    """One streamed item as its typed frame, or an `UnknownFrame` for any event without a type here."""
    env = _envelope(item)
    event = str(env.get("event") or "")
    if event in TYPED and isinstance(env.get("data"), dict):
        return cast(Frame, env)
    seq = env.get("seq")
    return UnknownFrame(event=event, seq=seq if isinstance(seq, int) else None, raw=env)


def read_frames(items: Iterable[Any]) -> Iterator[Frame]:
    for item in items:
        yield read_frame(item)


async def read_frames_async(items: AsyncIterable[Any]) -> AsyncIterator[Frame]:
    async for item in items:
        yield read_frame(item)
