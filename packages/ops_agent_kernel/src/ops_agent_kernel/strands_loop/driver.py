"""One turn's model and tool loop on Strands Agents, in the kernel's contract types (contract.py).

The kernel's rules (caps, gates, the step limit) live in the tool bodies and seams it passes in. Strands turns an
exception in a tool body into an error result the model reads, so a body's exception is held here and raised before
the next model request instead: the turn ends the way the kernel decided, and no request is spent after it.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from typing import Any, cast

import openai
from strands import Agent
from strands.agent.conversation_manager import NullConversationManager
from strands.hooks import BeforeModelCallEvent, BeforeToolCallEvent, HookProvider, HookRegistry
from strands.models.openai import OpenAIModel
from strands.tools.executors import SequentialToolExecutor
from strands.types._events import ToolResultEvent, ToolStreamEvent
from strands.types._snapshot import Snapshot
from strands.types.exceptions import EventLoopException, MaxTokensReachedException, ModelThrottledException
from strands.types.tools import AgentTool, ToolContext, ToolGenerator, ToolSpec, ToolUse

from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger
from ops_service_kit.settings import STOP_POLL_SECONDS

from ..context import Start, Tail, build
from ..contract import (
    AskedAgain,
    CallContext,
    LoopDone,
    LoopEvent,
    LoopPause,
    LoopPaused,
    LoopRefused,
    LoopTool,
    ModelEndpoint,
    ReplyEnded,
    SchemaMismatch,
    StepLimitReached,
    StepStarted,
    TextChunk,
    ToolEnded,
    ToolStarted,
    TurnStopped,
    WordsNotKept,
)
from ..joining import START, Words
from ..stopping import StopReads
from ..types import TokenUsage
from .state import PausedRun, decode, encode, joined, joined_note

log = get_logger(__name__)

PURPOSE_HEADER = "X-Call-Purpose"
APPROVAL = "approval"
REVIEW = "review"


def _cached(usage: dict[str, int]) -> int | None:
    """The cached input count in the loop library's usage, which holds one only when the provider reported it."""
    count = usage.get("cacheReadInputTokens")
    return None if count is None else int(count)


class _Run:
    """What one run shares between its model, its tools and its hook."""

    def __init__(
        self,
        tools: list[LoopTool],
        step_limit: Callable[[], int | None],
        stopped: Callable[[], Awaitable[bool]] | None = None,
        stop_every: float = STOP_POLL_SECONDS,
        words: Words | None = None,
    ) -> None:
        self.tools = {t.name: t for t in tools}
        # Asked before each model call and each tool call, and every `stop_every` seconds while an answer streams:
        # whether a person stopped the run.
        self.stopped = stopped
        self.stop = StopReads(stopped, stop_every)
        self.step_limit = step_limit
        self.step = 0
        self.requests = 0
        self.held: BaseException | None = None
        # Set when a person stopped the run and Strands may still end it as finished: a model call that was not made,
        # or a stop read while an answer streamed, which Strands sees only if another piece follows.
        self.cancelled = False
        self.events: list[LoopEvent] = []
        self.approved: set[str] = set()
        self.rejected: dict[str, str] = {}
        # The call this run was resumed on after a person approved it, and the words the model reads before its result.
        self.noted: tuple[str, str] | None = None
        self.paused: tuple[str, str, Json, str | None, Json | None] | None = None
        # Whether the model said, in its last answer, that it declines (`refusal`), which Strands drops.
        self.declined = False
        self.purpose = "turn"
        self.offered: list[str] = []
        # The person's words this run may take (joining.py), and the messages that carry those not read yet.
        self.words = words
        self.unread: list[Any] = []
        # The Strands agent running this run, which an interrupt is raised on.
        self.agent: Agent | None = None

    def raise_held(self) -> None:
        if self.held is not None:
            held, self.held = self.held, None
            raise held


# How long the reply waits for a call of its model to close.
CLOSE_WAIT_S = 1.0


class _Client:
    """The run's model client as Strands calls it, which keeps the stream each call opens. The SDK's stream holds
    itself (its iterator's frame names it), so one that is left unread stays open until the garbage collector runs,
    and the model writes on for nobody."""

    def __init__(self, client: Any, run: _Run) -> None:
        self.client = client
        self.run = run
        self.chat = self.completions = self
        self.opened: Any = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self.client, name)

    async def create(self, **request: Any) -> Any:
        self.run.declined = False
        self.opened = await self.client.chat.completions.create(**request)
        return self._read(self.opened)

    async def _read(self, opened: Any) -> AsyncIterator[Any]:
        async for chunk in opened:
            if any(getattr(choice.delta, "refusal", None) for choice in cast(list[Any], chunk.choices or [])):
                self.run.declined = True
            yield chunk

    async def hang_up(self) -> None:
        """Ends the call that is still open; one read to its end is closed already. A close that fails or hangs is
        logged and left: the reply ends as it was ending."""
        opened, self.opened = self.opened, None
        if opened is None:
            return
        try:
            async with asyncio.timeout(CLOSE_WAIT_S):
                await opened.close()
        except Exception as e:
            log.warning("agent.model_call.not_closed", error=type(e).__name__)


class _GatewayModel(OpenAIModel):
    """Strands' OpenAI model with the kernel's step limit, per-step tool offer and context (context.build), and
    each call's headers. A refusal comes back as LoopRefused with its status and body, never retried."""

    def __init__(
        self,
        endpoint: ModelEndpoint,
        run: _Run,
        start: Start,
        tail: Callable[[], Tail],
        params: Json,
        *,
        response_format: Json | None,
    ) -> None:
        self.http = _Client(endpoint.client, run)
        super().__init__(client=cast(Any, self.http), model_id=endpoint.model_id, params=dict(params))
        self.endpoint = endpoint
        self.run = run
        self.start = start
        self.tail = tail
        self.response_format = response_format
        self.call_headers: dict[str, str] = {}

    def format_request(self, *args: Any, **kwargs: Any) -> Json:
        request = super().format_request(*args, **kwargs)
        request["extra_headers"] = {**self.call_headers}
        # Strands always sends a tools list; Anthropic refuses an empty one, and a turn offering none needs no list.
        # The tool settings go with it: OpenAI and Anthropic refuse parallel_tool_calls or tool_choice without tools.
        if not request.get("tools"):
            for key in ("tools", "tool_choice", "parallel_tool_calls"):
                request.pop(key, None)
        if self.response_format is not None:
            request["response_format"] = self.response_format
        return request

    async def stream(  # type: ignore[override]
        self, messages: Any, tool_specs: Any = None, system_prompt: Any = None, **kwargs: Any
    ) -> AsyncIterator[Any]:
        run = self.run
        run.raise_held()
        limit = run.step_limit()
        if limit is not None and run.requests >= limit:
            raise StepLimitReached(f"The run may make {limit} model requests.")
        run.requests += 1
        run.step += 1
        run.events.append(StepStarted(run.step))
        at = CallContext("", run.step)
        specs = cast(list[ToolSpec], tool_specs or [])
        offered = [s for s in specs if (t := run.tools.get(s["name"])) is not None and await t.offered(at)]
        run.offered = [s["name"] for s in offered]
        headers = await self.endpoint.headers(run.purpose) if self.endpoint.headers is not None else {}
        self.call_headers = {PURPOSE_HEADER: run.purpose, **headers}
        started = time.perf_counter()
        usage: dict[str, int] = {}
        read = written = stopped = False
        run.stop.asked = time.monotonic()
        while True:
            try:
                built = build("turn", self.start, messages, self.tail())
                events = super().stream(cast(Any, built.messages), offered or None, built.system, **kwargs)
                while True:
                    # An answer that is written is read on, for what it cost comes last.
                    piece = anext(events, None)
                    event = await piece if written else await run.stop.beside(piece)
                    if event is None:
                        break
                    read = True
                    if "metadata" in event:
                        usage = cast(dict[str, int], cast(Json, event["metadata"]).get("usage") or {})
                    written = written or "messageStop" in event
                    yield event
                    stopped = stopped or run.stop.seen()
                    if stopped and not written:
                        raise TurnStopped
                break
            except TurnStopped:
                # What streamed so far stays; the rest is neither read nor written.
                stopped = True
                await self.http.hang_up()
                break
            except (ModelThrottledException, openai.APIStatusError) as e:
                refused = e.__cause__ if isinstance(e, ModelThrottledException) else e
                if not isinstance(refused, openai.APIStatusError):
                    raise
                if not read and await self._fall_back(refused.status_code, refused.body):
                    continue
                raise LoopRefused(refused.status_code, refused.body) from refused
        if stopped and run.agent is not None:
            # Strands ends an answer that breaks off here as cancelled, and starts no tool of one that is written.
            run.agent.cancel()
            run.cancelled = True
        if self.endpoint.answered is not None and (written or not stopped):
            took = time.perf_counter() - started
            spent = TokenUsage(
                int(usage.get("inputTokens") or 0), int(usage.get("outputTokens") or 0), 1, _cached(usage)
            )
            self.endpoint.answered(spent, took)
        if written and run.words is not None:
            # After the call is counted, and before Strands starts a tool of the answer.
            await run.words.answered()
            run.unread.clear()

    async def _fall_back(self, status: int, body: object) -> bool:
        """Moves this run's calls to the endpoint's fallback when it says this refusal falls back, with the headers
        the fallback names for the call."""
        spare, decide = self.endpoint.fallback, self.endpoint.falls_back
        if spare is None or decide is None or not decide(status, body):
            return False
        self.endpoint, self.http = spare, _Client(spare.client, self.run)
        self._custom_client = cast(Any, self.http)
        self.update_config(model_id=spare.model_id)
        headers = await spare.headers(self.run.purpose) if spare.headers is not None else {}
        self.call_headers = {PURPOSE_HEADER: self.run.purpose, **headers}
        return True


class _KernelTool(AgentTool):
    def __init__(self, run: _Run, spec: LoopTool) -> None:
        super().__init__()
        self.run = run
        self.spec = spec

    @property
    def tool_name(self) -> str:
        return self.spec.name

    @property
    def tool_spec(self) -> Any:
        return {
            "name": self.spec.name,
            "description": self.spec.description,
            "inputSchema": {"json": self.spec.input_schema},
        }

    @property
    def tool_type(self) -> str:
        return "python"

    async def stream(self, tool_use: ToolUse, invocation_state: Json, **kwargs: Any) -> ToolGenerator:
        run, call_id = self.run, str(tool_use["toolUseId"])
        arguments = cast(Json, dict(tool_use.get("input") or {}))
        ctx = CallContext(call_id, run.step, call_id in run.approved)
        run.events.append(ToolStarted(call_id, self.spec.name, arguments))
        if call_id in run.rejected:
            run.events.append(ToolEnded(call_id, True, run.rejected[call_id]))
            yield _result(call_id, False, run.rejected[call_id])
            return
        if not await self.spec.offered(ctx):
            # A tool its step did not offer: the model is told what it may call and the run goes on, within its step
            # limit.
            said = _unknown(self.spec.name, run.offered)
            run.events.append(ToolEnded(call_id, False, said))
            yield _result(call_id, False, said)
            return
        # Strands holds the tool until this event is read, so the kernel records the call as running before its body
        # updates it: a call shown only after it ran would reach the chat as two ends.
        yield ToolStreamEvent(tool_use, "started")
        try:
            said = await self.spec.call(ctx, arguments)
        except LoopPause as e:
            run.paused = (call_id, self.spec.name, arguments, e.reason, e.nested)
            # Raises Strands' interrupt: the run stops here and resumes at this call (driver.run).
            assert run.agent is not None, "a tool runs only inside its run's agent"
            ToolContext(tool_use=tool_use, agent=run.agent, invocation_state=invocation_state).interrupt(
                REVIEW, reason=e.reason
            )
            return
        except Exception as e:  # held and raised before the next request (module docstring)
            run.held = e
            yield _result(call_id, False, "Not run.")
            return
        ok = not (isinstance(said, dict) and set(cast(Json, said)) == {"error"})
        run.events.append(ToolEnded(call_id, ok, said))
        # Only the model reads the note: the call's recorded result stays what the tool returned.
        note = run.noted[1] if run.noted is not None and run.noted[0] == call_id else ""
        yield _result(call_id, True, said, note)


def _unknown(name: str, offered: list[str]) -> str:
    available = f"Available tools: {', '.join(repr(n) for n in sorted(offered))}" if offered else "No tools available."
    return f"Unknown tool name: {name!r}. {available}"


def _result(call_id: str, ok: bool, said: Any, note: str = "") -> ToolResultEvent:
    """A call's result as the model reads it, after `note` when the kernel has words about the call itself."""
    text = said if isinstance(said, str) else json.dumps(said, default=str)
    status = "success" if ok else "error"
    if note:
        return ToolResultEvent({"toolUseId": call_id, "status": status, "content": [{"text": note}, {"text": text}]})
    return ToolResultEvent({"toolUseId": call_id, "status": status, "content": [{"text": text}]})


class _Stop(HookProvider):
    """A run a person stopped makes no further model call and starts no further tool. Strands' own cancel, set at the
    next call, keeps a tool from starting and ends the run with stop reason `cancelled`; a model call is refused by
    its event as well, so its request is never sent. A call already running ends as it would."""

    def __init__(self, run: _Run) -> None:
        self.run = run

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self.before)
        registry.add_callback(BeforeToolCallEvent, self.before)

    async def before(self, event: BeforeModelCallEvent | BeforeToolCallEvent) -> None:
        if self.run.stopped is not None and await self.run.stopped():
            event.agent.cancel()
            if isinstance(event, BeforeModelCallEvent):
                # Strands' cancel alone ends a model call only once its request is sent; the event's own keeps the
                # request from going out, and ends the run as finished, which _turns reads from `cancelled`.
                event.cancel = True
                self.run.cancelled = True


def _held(run: _Run, event: BeforeToolCallEvent) -> str | None:
    """What this call is told when the model's step that holds it also asks the caller's question: the calls of a step
    run one at a time in the model's order, so one listed before the question would otherwise save."""
    uses = (use for b in event.agent.messages[-1]["content"] if (use := b.get("toolUse")))
    return next((spec.holds for use in uses if (spec := run.tools.get(use["name"])) and spec.holds), None)


class _Gate(HookProvider):
    """A gated call stops for a person before it runs. A refused one (`barred`) is not asked about: its body says
    why it does not run."""

    def __init__(self, run: _Run) -> None:
        self.run = run

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.before)

    def before(self, event: BeforeToolCallEvent) -> None:
        if event.agent.cancel_signal.is_set():
            return  # stopped (_Stop, registered first): the call does not run, so nobody is asked about it
        run, use = self.run, event.tool_use
        spec = run.tools.get(use["name"])
        call_id = str(use["toolUseId"])
        if spec is None:
            # A name the run has no tool for (guessed, or a deferred one not found yet): recorded, and the model is
            # told the names it may call.
            arguments = cast(Json, dict(use.get("input") or {}))
            said = _unknown(str(use["name"]), run.offered)
            run.events.append(ToolStarted(call_id, str(use["name"]), arguments))
            run.events.append(ToolEnded(call_id, False, said))
            event.cancel_tool = said
            return
        arguments = cast(Json, dict(use.get("input") or {}))
        if spec.waits_for_question and (said := _held(run, event)) is not None:
            run.events.append(ToolStarted(call_id, spec.name, arguments))
            run.events.append(ToolEnded(call_id, False, said))
            event.cancel_tool = said
            return
        if not spec.gated or spec.barred(arguments) is not None:
            return
        if spec.approved(arguments):
            run.approved.add(call_id)
            return
        run.paused = (call_id, spec.name, arguments, None, None)
        # On the resumed run this returns the person's answer instead of stopping.
        answer = event.interrupt(APPROVAL)
        if answer == "approved":
            run.approved.add(call_id)
            return
        said = run.rejected.setdefault(call_id, str(answer))
        run.events.append(ToolStarted(call_id, spec.name, arguments))
        run.events.append(ToolEnded(call_id, True, said))
        event.cancel_tool = said


class _Words(HookProvider):
    """Gives the next model call the words the person added since the last one, each a message of its own after the
    tool results. Strands copies the messages for the request once its hooks have run."""

    def __init__(self, run: _Run, words: Words) -> None:
        self.run = run
        self.words = words

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self.before)

    async def before(self, event: BeforeModelCallEvent) -> None:
        run, messages = self.run, event.agent.messages
        if event.cancel or event.agent.cancel_signal.is_set() or run.held is not None:
            return  # stopped (_Stop, registered first), or a tool ended the reply: no request follows
        results = [b["toolResult"]["toolUseId"] for b in messages[-1]["content"] if "toolResult" in b]
        if not results and run.requests:
            return  # an answer asked again; a new reply's first request takes words before any tool result
        held = {i for m in messages if (i := joined(cast(Json, m))) is not None}
        try:
            taken = await self.words.at(results[-1] if results else START, run.requests + 1, held)
        except WordsNotKept as e:
            run.held = e
            return
        run.unread = [{"role": "user", "content": [{"text": j.text}], "metadata": joined_note(j.id)} for j in taken]
        messages.extend(run.unread)


def _agent(model: OpenAIModel, run: _Run, messages: list[Json]) -> Agent:
    run.agent = Agent(
        model=model,
        messages=cast(Any, messages),
        tools=[_KernelTool(run, t) for t in run.tools.values()],
        hooks=[_Stop(run), _Gate(run), *([_Words(run, run.words)] if run.words is not None else [])],
        callback_handler=None,
        # The kernel keeps the whole history; Strands' default window would trim it.
        conversation_manager=NullConversationManager(),
        # Calls run one at a time, in the order the model asked, so each body sees the ones before it.
        tool_executor=SequentialToolExecutor(),
        retry_strategy=None,
    )
    return run.agent


def run(
    *,
    endpoint: ModelEndpoint,
    tools: list[LoopTool],
    start: Start,
    tail: Callable[[], Tail],
    history: list[Json],
    prompt: str | None,
    step_limit: Callable[[], int | None],
    params: Json,
    paused: bytes | None = None,
    decision: tuple[bool, str] | None = None,
    response_format: Json | None = None,
    check: Callable[[str], str | None] | None = None,
    unfinished: Callable[[], str | None] | None = None,
    exchanged: list[Json] | None = None,
    stopped: Callable[[], Awaitable[bool]] | None = None,
    stop_every: float = STOP_POLL_SECONDS,
    words: Words | None = None,
) -> AsyncGenerator[LoopEvent]:
    """One run of the loop: a new one from `history` and `prompt`, or the run `paused` wrote, resumed with the
    person's `decision` (approved, and the words the model is told of it: on a rejection in place of the call's result,
    on an approval before it, none when empty). Ends with LoopPaused or LoopDone.
    Every request begins with `start`; `tail` is asked before each one for the instructions that can have changed.
    `check` names what is wrong with a final answer (its schema); the model gets one more try. `unfinished` gives
    what to ask when the answer leaves something undone, each time after an AskedAgain and with the tools on offer;
    the run goes on until it gives nothing, so its owner bounds how often it asks. `exchanged` is kept filled with the
    run's messages, so a caller still has them when the run raises.
    `stopped` says whether a person stopped the run; asked before each model and tool call, every `stop_every` seconds
    while an answer streams, and before the run pauses for an approval, a yes raises TurnStopped. Nobody waits for one
    made while the answer streams (stopping.py).
    `words` are what the person adds while the run goes on (joining.py); None takes none."""
    kept = exchanged if exchanged is not None else []
    return _run(
        endpoint,
        tools,
        start,
        tail,
        history,
        prompt,
        step_limit,
        params,
        paused,
        decision,
        response_format,
        check,
        unfinished,
        kept,
        stopped,
        stop_every,
        words,
    )


async def _run(  # noqa: PLR0917 - run()'s keywords, passed on in order
    endpoint: ModelEndpoint,
    tools: list[LoopTool],
    start: Start,
    tail: Callable[[], Tail],
    history: list[Json],
    prompt: str | None,
    step_limit: Callable[[], int | None],
    params: Json,
    paused: bytes | None,
    decision: tuple[bool, str] | None,
    response_format: Json | None,
    check: Callable[[str], str | None] | None,
    unfinished: Callable[[], str | None] | None,
    exchanged: list[Json],
    stopped: Callable[[], Awaitable[bool]] | None,
    stop_every: float,
    words: Words | None,
) -> AsyncGenerator[LoopEvent]:
    loop = _Run(tools, step_limit, stopped, stop_every, words)
    model = _GatewayModel(endpoint, loop, start, tail, params, response_format=response_format)
    if paused is not None:
        was = decode(paused)
        agent = _agent(model, loop, [])
        agent.load_snapshot(Snapshot.from_dict(was.snapshot))
        approved, said = decision or (False, "")
        if approved:
            loop.approved.add(was.tool_call_id)
            loop.noted = (was.tool_call_id, said) if said else None
        else:
            loop.rejected[was.tool_call_id] = said
        asked: Any = [
            {"interruptResponse": {"interruptId": was.interrupt_id, "response": "approved" if approved else said}}
        ]
    else:
        agent = _agent(model, loop, copy.deepcopy(history))
        asked = prompt if prompt is not None else []
    pausing = False
    try:
        async for event in _turns(agent, loop, start, asked, check, unfinished=unfinished):
            pausing = isinstance(event, LoopPaused)
            yield event
    finally:
        # Words no written answer followed wait again, so a call made from these messages must not use them.
        if loop.unread:
            agent.messages[:] = [m for m in agent.messages if not any(m is u for u in loop.unread)]
        exchanged[:] = _messages(agent)
        # However the run ends (a stop, the reply's time limit, a reader that left), its model writes no further.
        await model.http.hang_up()
        if words is not None:
            await words.leave(put_back=not pausing)


async def _turns(
    agent: Agent,
    loop: _Run,
    start: Start,
    asked: Any,
    check: Callable[[str], str | None] | None,
    *,
    unfinished: Callable[[], str | None] | None,
) -> AsyncIterator[LoopEvent]:
    corrected = False
    while True:
        text = ""
        result: Any = None
        try:
            async for event in agent.stream_async(asked):
                for queued in loop.events:
                    yield queued
                loop.events.clear()
                if chunk := event.get("data"):
                    text += str(chunk)
                    yield TextChunk(str(chunk))
                if "result" in event:
                    result = event["result"]
        except MaxTokensReachedException:
            raise ReplyEnded("length") from None
        except EventLoopException as e:
            # Strands wraps what a later cycle raised; the kernel ends the turn on the exception itself.
            cause = e.__cause__
            if isinstance(cause, MaxTokensReachedException):
                raise ReplyEnded("length") from None
            raise (cause if isinstance(cause, Exception) else e) from None
        for queued in loop.events:
            yield queued
        loop.events.clear()
        if loop.cancelled or loop.stop.told() or (result is not None and result.stop_reason == "cancelled"):
            # A yes may come back after the last look between two pieces. A stop wins over what a tool's body held for
            # the loop to raise (a spent budget): nothing is written after it.
            raise TurnStopped
        loop.raise_held()
        if result is not None and result.stop_reason == "interrupt" and loop.paused is not None:
            if loop.stopped is not None and await loop.stopped():
                # Stopped while the call that asks for an approval ran: the run ends, and waits for nobody.
                raise TurnStopped
            call_id, name, arguments, reason, nested = loop.paused
            interrupt = result.interrupts[0].to_dict()
            snapshot = agent.take_snapshot(preset="session").to_dict()
            yield LoopPaused(
                call_id,
                name,
                arguments,
                reason,
                encode(PausedRun(snapshot, interrupt["id"], call_id)),
                _messages(agent),
                nested,
            )
            return
        if result is not None and result.stop_reason in ("content_filtered", "guardrail_intervened"):
            raise ReplyEnded("content_filter")
        if check is not None and not text.strip():
            # Asking again for JSON pays for the same refusal, and "not JSON" would misname it.
            raise ReplyEnded("empty")
        if loop.declined:
            raise ReplyEnded("declined")
        problem = check(text) if check is not None else None
        if problem is None:
            if unfinished is not None and (more := unfinished()) is not None:
                yield AskedAgain()
                asked = _correction(start, more)
                continue
            usage = cast(dict[str, int], result.metrics.accumulated_usage if result is not None else {})
            yield LoopDone(
                text,
                _messages(agent),
                int(usage.get("inputTokens", 0)),
                int(usage.get("outputTokens", 0)),
                loop.requests,
                cached_input_tokens=_cached(usage),
            )
            return
        if corrected:
            raise SchemaMismatch(problem)
        corrected = True
        asked = _correction(start, f"{problem}. Answer again, matching the schema.")


def _correction(start: Start, text: str) -> list[Json]:
    """What the run is asked next, about the answer it gave. Its request is written with the tail of that moment, as
    each of the loop's is."""
    return build("correction", start, [{"role": "user", "content": [{"text": text}]}], Tail(())).messages


def chat_messages(messages: list[Json]) -> list[Json]:
    """A run's messages as OpenAI chat messages, for a call made outside the loop over what the run exchanged (a
    correction, the closing answer at the budget: structured.py)."""
    return cast(list[Json], OpenAIModel.format_request_messages(cast(Any, messages)))


def _messages(agent: Agent) -> list[Json]:
    return cast(list[Json], copy.deepcopy(list(agent.messages)))
