"""What the kernel needs from outside, as Protocols; the caller constructs them and tests swap in fakes (spec 15 9)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from ops_contracts.chat import SignedIn
from ops_service_kit.http import Json
from ops_service_kit.settings import STOP_POLL_SECONDS

from .contract import ModelEndpoint
from .events import ToolInputAvailable, ToolOutput
from .tool_cache import ToolCaches
from .types import Passage


@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    output: Any
    # A view payload (spec 07 CD-4) the tool returned with its result, rendered as a widget by the host.
    view: Json | None = None
    # Why the call must wait for a person before it runs (the gateway's check before sending); the kernel
    # pauses the turn for approval with it, as a gated write's.
    needs_review: str | None = None
    # What the model is told in place of `output`, when the person is shown the outcome another way (a Connect card):
    # a plain line with no code, link or address to repeat. `output` stays on the call record for the card.
    for_model: Any = None
    # The call failed in a way that may pass, so the kernel may send the same lookup again in this reply (tool_rules);
    # the port that knows the failure's code says so. Read as the call ends and kept nowhere.
    may_pass: bool = False
    # The system answered that it will not run the call as asked. False for any other failure, one whose reason is not
    # known included, which is told as an outage.
    refused_as_asked: bool = False
    # False for an answer that holds for this reply only: the conversation does not keep it, so the same read asked
    # again is sent again.
    keep: bool = True
    # The call did not run and a card in the chat asks the person who asked to act first (sign in, choose an account).
    asks_person: bool = False
    # The call passes the conversation to another agent, so a reply that says nothing after it has ended.
    passes_on: bool = False
    # Whose login of the app the call ran as (the gateway's `signedIn`: the team's or the person's), for the chat card.
    signed_in: SignedIn | None = None
    # With `needs_review`: the pause belongs to another turn this call ran (a helper agent's, on its own thread), so the
    # asking turn's interrupt names it ({threadId, interruptId}) and its decision is that turn's.
    nested: Json | None = None
    # A person declined a change the call's own work asked for (a helper agent's), so the plan step it was made for
    # ends as not approved.
    declined: bool = False
    # The work the call started goes on, or has stopped part-way, after it answered: the words that name it (a workflow
    # and its run). The call worked, but has no result yet.
    not_ended: str | None = None
    # The work has not ended either, but it waits for a person who answers it elsewhere: the words that name it. The
    # step that started it is done with it, and nobody may be told that it finished.
    waits_for_person: str | None = None
    # The run the call started or met, when it has one: a plan step points to it, and a later reply reads it.
    run_id: str | None = None


@dataclass
class Calling:
    """One tool call as its tool's owner sees it beside the arguments: the skill step that makes it, and a place to
    say what it started before it has answered."""

    # The id of the running skill's attempt at its step (`RunningSkill.attempt_id`) when that step makes the call.
    step: str | None = None
    # What the call would answer now, told by the tool's owner once the work it starts exists (`started`): a call
    # the reply's time limit cuts off while it waits is then stored as started, not as never run.
    so_far: ToolOutcome | None = None
    # Called with it once, while the call still waits.
    on_started: Callable[[ToolOutcome], None] | None = None


CALLING: ContextVar[Calling | None] = ContextVar("ops_calling", default=None)


@contextmanager
def stepping(step: str | None, on_started: Callable[[ToolOutcome], None] | None = None) -> Generator[Calling]:
    """Tool calls made inside know the skill step that makes them (None: no step does)."""
    calling = Calling(step, on_started=on_started)
    token = CALLING.set(calling)
    try:
        yield calling
    finally:
        CALLING.reset(token)


def current_step() -> str | None:
    """The attempt at a skill step that makes the running tool call, as `stepping` set it."""
    calling = CALLING.get()
    return calling.step if calling is not None else None


def started(so_far: ToolOutcome) -> None:
    """Says what the running call has started, before it answers; outside a kernel call it says it to nobody."""
    calling = CALLING.get()
    if calling is not None:
        calling.so_far = so_far
        if calling.on_started is not None:
            calling.on_started(so_far)


@dataclass(frozen=True)
class SearchGrant:
    """The knowledge bases whoever makes a tool call was given (ids or names), or every base of its team. It travels
    beside the call's arguments, which the model writes, and search_knowledge reads nothing outside it."""

    bases: tuple[str, ...] = ()
    all_team: bool = False


SEARCH_GRANT: ContextVar[SearchGrant | None] = ContextVar("ops_search_grant", default=None)


@contextmanager
def searching(grant: SearchGrant | None) -> Generator[None]:
    """Tool calls made inside carry `grant`; None carries none, whatever an outer call was given."""
    token = SEARCH_GRANT.set(grant)
    try:
        yield
    finally:
        SEARCH_GRANT.reset(token)


class ToolExecutor(Protocol):
    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        """Runs one granted tool. `key` is the idempotency key; writes carry the approval token."""
        ...


class BudgetReachedError(Exception):
    """Raised by the model port in place of a model call the turn's budget no longer covers. The kernel ends the
    reply, first asking for one closing answer with no tools (purpose "closing"), which the gateway admits once per
    replay key; a refused closing call ends the reply with the budget notice alone."""

    def __init__(self) -> None:
        super().__init__("The budget this reply spends from is spent.")


# Sent on every model call: what the call is for. The models gateway admits a "closing" call once per replay key past
# a spent budget, and "check" or "judge" calls up to its cap; a "turn" call is refused there.
PURPOSE_HEADER = "X-Call-Purpose"


class ModelSource(Protocol):
    """Where a turn's model calls go, by the alias its agent was published with."""

    def model_for(self, alias: str) -> ModelEndpoint: ...


class KnowledgeUnavailableError(Exception):
    """The knowledge service cannot be asked (down, or none configured): the turn says so rather than answer uncited."""


class KnowledgePort(Protocol):
    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
        """Passages for `query` from `kb_ids`, best first, as many as the bases' own settings return; raises
        KnowledgeUnavailableError when it cannot answer. A `KnowledgeFound` also carries each base's answer settings."""
        ...


@dataclass(frozen=True)
class Waiting:
    """Words the person sent while the reply runs, not yet read by it."""

    id: str
    text: str


@dataclass(frozen=True)
class Joined:
    """Words a run of the reply took. `place` is the id of the last tool call before them, or joining.START."""

    id: str
    text: str
    place: str


class JoinPort(Protocol):
    """The words a person adds to one running reply (joining.py). The caller gives one per turn, for that reply and
    that person. A run that repeats the reply (a recovery, a retry) answers `waiting` with nothing: the kernel cannot
    tell a repeat from a first run, and only puts back what `recorded` returns.

    Each call must come back, or raise, within a short limit of its own. The kernel sets none except on `release`,
    and a call that hangs holds up the reply and its Stop."""

    async def recorded(self) -> list[Joined]:
        """What earlier runs of this reply took, with the places. Read once, before the run's first model call. When
        it raises, the reply ends as failed."""
        ...

    async def waiting(self) -> list[Waiting]:
        """What waits for this reply, oldest first. When it raises, the reply goes on and the words wait."""
        ...

    async def allowed(self) -> bool | None:
        """Whether the person may use the agent, by their rights as they are now; None when that cannot be told: the
        words then wait."""
        ...

    async def join(self, ids: list[str], place: str) -> list[str]:
        """Records the words as taken at `place` and returns the ids really taken, as one may have been taken back
        since it was read. When it raises, the reply ends as failed and the ids are given to `release`, as they may
        have been taken."""
        ...

    async def answered(self, ids: list[str]) -> None:
        """The model's answer to a request that carried the words is written: they count as read. When it raises, the
        reply ends as failed before a tool of that answer starts."""
        ...

    async def release(self, ids: list[str]) -> None:
        """The run ended with no answer to a request that carried the words: they wait again. An id that was never
        taken, or is read, refused or waiting, is left as it is and is no error."""
        ...

    async def refuse(self, id: str, reason: str) -> None:
        """The words are not taken and no longer wait; `reason` is what the person is told."""
        ...


@dataclass(frozen=True)
class KernelPorts:
    model: ModelEndpoint
    tools: ToolExecutor
    knowledge: KnowledgePort
    # When set, each turn runs on `models.model_for(settings.model_alias)`; otherwise every turn runs on `model`.
    models: ModelSource | None = None
    # The reads of the conversation and person a call is made for (tool_cache.py); None reads every time.
    tool_caches: ToolCaches | None = None
    # Whether a person stopped the turn under way, asked before each model call and each tool call, and every
    # `stop_every_s` seconds while a model answers; None never stops. Nobody waits for an ask made while a model
    # answers, and one that fails counts as not stopped.
    stop: Callable[[], Awaitable[bool]] | None = None
    stop_every_s: float = STOP_POLL_SECONDS
    # Told each call that says what it started while it still waits (`started`), as the call and the plan then stand, so
    # a reply that is never finished has kept it; None tells nobody.
    told: Callable[[ToolInputAvailable | ToolOutput], None] | None = None
    # The words a person adds to this reply while it runs, read before a model call; None reads none, and the turn's
    # requests are what they are without it.
    joins: JoinPort | None = None
