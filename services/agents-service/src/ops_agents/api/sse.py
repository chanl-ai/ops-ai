"""The one way a route of this service answers with a stream of events."""

from __future__ import annotations

from collections.abc import AsyncIterable, Mapping

from sse_starlette import EventSourceResponse

# A line sent while nothing happens, so a reader and every proxy between know the connection is alive.
KEEP_ALIVE_S = 15
# A proxy that compresses (the website chat's own host does) holds events back until its buffer fills; `no-transform`
# has it pass each on as it comes. X-Accel-Buffering, for a proxy that buffers, comes with the response class.
HEADERS = {"Cache-Control": "no-store, no-transform"}


def event_stream(frames: AsyncIterable[Mapping[str, str]]) -> EventSourceResponse:
    return EventSourceResponse(frames, sep="\n", ping=KEEP_ALIVE_S, headers=HEADERS)
