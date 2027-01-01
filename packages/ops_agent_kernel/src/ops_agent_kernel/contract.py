"""What the kernel needs from the agent loop library under it, in the kernel's own types.

The kernel runs a turn's tools, its approvals and its budget; the loop calls the model and the tools in turn. Only
`strands_loop/` imports a loop library; everything it is handed and hands back is defined here, so the kernel's
rules are the same whichever loop runs them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from ops_service_kit.http import Json

from .types import TokenUsage

# What the model reads before the result of a call a person approved, in the reply that goes on and in later messages.
# It names nobody: who decided is on the review, for the people who may read it.
APPROVED = "A person reviewed this call and approved it before it ran."
# What an earlier call is sent with in place of its result once a long conversation has no room for it.
RESULT_LEFT_OUT = (
    "This call ran earlier in the conversation; its result is left out here. Look the data up again if you need it, "
    "and never repeat a change."
)
# What stands in place of a result, and of the passages found beside a question, once their agent may not read them.
RESULT_WITHHELD = (
    "What this call returned is left out here, because you may not read it any more. Never make a change again because "
    "its result is not shown."
)
PASSAGES_WITHHELD = "What was found for this question is left out here, because you may not read it any more."


# How the result of a call a person declined begins.
DECLINED = "A person reviewed this call and declined it, so it was not made."


# How the result of an earlier call that brought none begins in a later message: one that surely did nothing, one whose
# last attempt was refused before it was sent, and one nobody knows the end of.
NOT_MADE = (
    "This call was asked for, but it did not go through, so it changed nothing. Never say that it was done, or that it "
    "was not asked for."
)
NOT_SENT = (
    "This call was asked for, and this attempt was refused before it was sent. If the same change was tried before, "
    "that one may have been made: check before you make it again. Never say that it was not asked for."
)
MAY_BE_MADE = (
    "This call was asked for, and it brought no result. If it was a change, it may have been made: check before you "
    "make it again. Never say that it was not asked for."
)


def declined(reason: str | None) -> str:
    """What a call a person declined returns to the model in place of a result."""
    return f"{DECLINED} Their reason: {reason or 'none given'}"


@dataclass(frozen=True)
class CallContext:
    """What a tool body is told about its call: its id, the model step it was asked on (1 is the first request of
    the run), and whether a person approved it."""

    tool_call_id: str
    run_step: int
    tool_call_approved: bool = False


@dataclass(frozen=True)
class ModelEndpoint:
    """Where the loop sends model calls: an OpenAI-compatible client (models-service's gateway), the alias it asks
    for, the headers each call names (tenant, budget, replay key), computed in the kernel's task per call, and who is
    told what each answered call spent and its seconds (the run's step record), in the same task. A call `falls_back`
    refuses (its status and body) is sent once more to `fallback`, before anything of its answer is read."""

    client: Any
    model_id: str
    headers: Callable[[str], Awaitable[dict[str, str]]] | None = None
    answered: Callable[[TokenUsage, float], None] | None = None
    fallback: ModelEndpoint | None = None
    falls_back: Callable[[int, object], bool] | None = None


@dataclass
class LoopTool:
    """One tool as the loop offers it. `offered` is asked before every model request; `gated` pauses the call for a
    person before it runs unless `barred` says it is refused anyway."""

    name: str
    description: str
    input_schema: Json
    call: Callable[[CallContext, Json], Awaitable[Any]]
    offered: Callable[[CallContext], Awaitable[bool]]
    gated: bool = False
    # A call of it may change something, so it does not run in a step that asks the caller's question.
    waits_for_question: bool = False
    # Set on that question's tool: what such a call is told instead.
    holds: str | None = None
    barred: Callable[[Json], str | None] = field(default=lambda _: None)
    # A call with these arguments a person approved before the run started: a gated one runs without stopping again.
    approved: Callable[[Json], bool] = field(default=lambda _: False)


class LoopPause(Exception):
    """Raised by a tool body: the call waits for a person (the gateway would not send it without one)."""

    def __init__(self, reason: str | None = None, nested: Json | None = None) -> None:
        super().__init__(reason or "approval needed")
        self.reason = reason
        # The other turn the pause belongs to (ToolOutcome.nested); None for the call's own.
        self.nested = nested


class StepLimitReached(Exception):
    """The run would make more model requests than its step limit allows."""


class SchemaMismatch(Exception):
    """The final answer did not match the turn's output schema, after one more try."""


class TurnStopped(BaseException):
    """A person stopped the turn while it ran (KernelPorts.stop): no model call or tool call started after it. Not an
    `Exception`, so code that goes on after a model call that failed never takes a stop for one."""


class WordsNotKept(Exception):
    """Words the person added to the running reply could not be put back, recorded or marked as read: the reply ends
    rather than go on without them."""


class ReplyEnded(Exception):
    """A reply ended with no whole answer: `length` (the provider's length limit), `content_filter`, `declined` (the
    model said it will not answer) or `empty` (it sent nothing; with structured output asked for, also a decline)."""

    def __init__(self, reason: Literal["length", "content_filter", "declined", "empty"]) -> None:
        super().__init__(f"reply ended: {reason}")
        self.reason: Literal["length", "content_filter", "declined", "empty"] = reason


class LoopRefused(Exception):
    """The model endpoint refused a call: its HTTP status and the body it sent."""

    def __init__(self, status: int, body: object) -> None:
        super().__init__(f"model call refused ({status})")
        self.status = status
        self.body = body


@dataclass(frozen=True)
class StepStarted:
    step: int


@dataclass(frozen=True)
class TextChunk:
    text: str


@dataclass(frozen=True)
class ToolStarted:
    tool_call_id: str
    name: str
    arguments: Json


@dataclass(frozen=True)
class ToolEnded:
    tool_call_id: str
    ok: bool
    content: Any


@dataclass(frozen=True)
class LoopPaused:
    """The run stopped at a call waiting for a person. `state` is opaque outside the loop that wrote it."""

    tool_call_id: str
    name: str
    arguments: Json
    reason: str | None
    state: bytes
    messages: list[Json]
    nested: Json | None = None


@dataclass(frozen=True)
class LoopDone:
    text: str
    messages: list[Json]
    input_tokens: int
    output_tokens: int
    requests: int
    # The part of input_tokens read from the provider's cache; None when no call of the loop reported it.
    cached_input_tokens: int | None = None


@dataclass(frozen=True)
class AskedAgain:
    """The model was asked for another answer (`run`'s `unfinished`). The one before is taken back, but for the words
    of earlier steps when the last one wrote none; one the caller only had something to add to stands until the model
    has more to show (`TurnState.first`)."""


LoopEvent = StepStarted | TextChunk | ToolStarted | ToolEnded | AskedAgain | LoopPaused | LoopDone
