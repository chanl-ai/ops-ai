"""The thread stream's frames: what `POST /v1/threads/{id}/runs/stream` sends, one `{event, runId, seq, node?, data?}`
envelope per Server-Sent Event, on agent and workflow threads alike.

The events a reader shows a person (plan, mode, hand-over) have typed data here; every other event is a `ThreadFrame`
with open data, so a reader built before an event existed still reads it (SDK readers return it as an unknown frame).
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, JsonValue

from .chat import ModeStep
from .wire import ServiceShape, WireModel


class PlanStepData(WireModel):
    title: str
    status: Literal["todo", "doing", "done", "blocked", "skipped"]
    note: str | None = None


class PlanData(WireModel):
    """The turn's plan, sent whole each time it changes; `revision` counts the replans."""

    title: str
    steps: Annotated[list[PlanStepData], Field(min_length=1)]
    revision: int


class HandoffData(ServiceShape):
    """The conversation went to another agent, with the message it starts from."""

    to: str
    to_name: str
    message: str


class _Envelope(WireModel):
    run_id: str
    seq: int
    node: str | None = None


class PlanFrame(_Envelope):
    event: Literal["plan"]
    data: PlanData


class ModeFrame(_Envelope):
    """A way of working the turn used for the first time, at the step it started."""

    event: Literal["mode"]
    data: ModeStep


class HandoffFrame(_Envelope):
    event: Literal["handoff"]
    data: HandoffData


class ThreadFrame(_Envelope):
    """Any other event: run_start, node_start, text, tool_start, tool_end, turn, interrupt, end, error and the rest."""

    event: str
    data: JsonValue = None


# anyOf, not oneOf: a plan frame is also a valid ThreadFrame, and a reader takes the first typed member that fits.
StreamFrame = PlanFrame | ModeFrame | HandoffFrame | ThreadFrame
