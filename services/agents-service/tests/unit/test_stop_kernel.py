"""A reply a person stops, by failure mode: the next tool of the same step starts or the model is called once more;
the answer goes on being written, or a read of the stop that fails or never answers ends or holds the reply; what the
reply spent, or the change it left unsent, is not told; a guarded agent's unchecked words stay; a budget notice is
written in place of the stop; the reply waits for an approval of a call it was stopped during; the model goes on
writing, at a cost, an answer the reply has left; a silent model keeps a stopped reply waiting; and a finished answer is
still judged, checked or written again."""

from __future__ import annotations

import asyncio
import contextlib
import gc
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from typing import Any, cast

import httpx2
import pytest
from structlog.testing import capture_logs

from ops_agent_kernel import stopping
from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.events import Interrupted, TextDelta, TextReplaced, TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.models import ModelsServiceModels
from ops_agent_kernel.ports import BudgetReachedError, KernelPorts, ToolOutcome
from ops_agent_kernel.strands_loop import driver
from ops_agent_kernel.testing import (
    Answer,
    Reply,
    ScriptedModel,
    Structured,
    ToolCall,
    last_user_text,
    trailing_tool_results,
)
from ops_agent_kernel.types import (
    AgentSettings,
    Guardrail,
    LoopSettings,
    PromptFragment,
    ToolGrant,
    TurnRequest,
)
from ops_service_kit.http import Json
from tests.conftest import SCRIPTED_URL, model_on, scripted
from tests.unit.test_kernel import SETTINGS, FixedKnowledge
from tests.unit.test_loop_kinds import HELD, HOLD, NOT_SENT, PLANNED, in_turn
from tests.unit.test_loop_kinds import SETTINGS as LOOP_SETTINGS

LOOKUP = ToolGrant(
    "lookup",
    "bank",
    "Looks up an account.",
    "read",
    {"type": "object", "properties": {"account": {"type": "string"}}, "required": ["account"]},
)


class StoppedDuringTheFirstCall:
    """The systems the reply reads: Stop is pressed while the first call runs, and that call ends as `ends` says."""

    def __init__(self, ends: ToolOutcome | Exception | None = None) -> None:
        self.pressed = False
        self.ran: list[str] = []
        self.ends = ends if ends is not None else ToolOutcome(True, {"balance": "120.00"})

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.ran.append(str(arguments["account"]))
        self.pressed = True
        if isinstance(self.ends, Exception):
            raise self.ends
        return self.ends

    async def stopped(self) -> bool:
        return self.pressed


class OverBudget(StoppedDuringTheFirstCall):
    """The systems of a conversation whose budget is spent by its first call."""

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        raise BudgetReachedError


def one_call_a_step(requests: list[int]) -> Any:
    def model(messages: list[Json], tools: list[Json]) -> Answer:
        requests.append(len(trailing_tool_results(messages)))
        if trailing_tool_results(messages):
            return "CHQ-1 holds 120.00."
        return Reply("Looking it up.", [ToolCall("lookup", {"account": "CHQ-1"})])

    return model


async def stopped_turn(systems: StoppedDuringTheFirstCall, model: Any) -> tuple[list[Any], Any]:
    req = TurnRequest("t1", "r1", SETTINGS, [LOOKUP], user_turn="What do CHQ-1 and CHQ-2 hold?")
    ports = KernelPorts(model=model_on(model), tools=systems, knowledge=FixedKnowledge([]), stop=systems.stopped)
    events = [e async for e in run_turn(req, ports)]
    return events, cast(TurnFinished, events[-1]).result


async def test_a_reply_stopped_while_a_tool_runs_calls_no_model_and_no_tool_after_it_and_ends_stopped() -> None:
    systems = StoppedDuringTheFirstCall()
    requests: list[int] = []

    def model(messages: list[Json], tools: list[Json]) -> Answer:
        # Two calls in one step: Stop lands during the first, so the second is the next thing that would start.
        requests.append(len(trailing_tool_results(messages)))
        if trailing_tool_results(messages):
            return "Both looked up."
        calls = [ToolCall("lookup", {"account": "CHQ-1"}), ToolCall("lookup", {"account": "CHQ-2"})]
        return Reply("Looking both up.", calls)

    _, result = await stopped_turn(systems, model)

    assert systems.ran == ["CHQ-1"], "the call that was running ends; the next one of its step never starts"
    assert requests == [0], f"the model was asked again after Stop: {requests}"
    assert (result.status, result.stop_reason) == ("completed", "cancelled"), result
    assert result.text == "Looking both up.", "what was written before Stop is kept"


SIXTY_WORDS = " ".join(f"word{n}" for n in range(60))
# An interval of nothing: a read of the stop starts at every piece of the answer when none is out.
EVERY_PIECE = 0
# The words arrive in pieces over this many seconds, so what runs beside the reply gets its turn between two of them.
WRITTEN = Reply(SIXTY_WORDS, over=0.3)


async def test_a_stop_read_that_fails_leaves_the_answer_going_and_the_next_yes_ends_it_with_no_later_call() -> None:
    calls: list[str] = []

    def model(messages: list[Json], tools: list[Json]) -> Answer:
        calls.append(last_user_text(messages)[:40])
        return WRITTEN if len(calls) == 1 else scripted(messages, tools)  # the rubric's judge, were it asked

    pressed = False
    reads = 0

    async def stopped() -> bool:
        # Stop is pressed at the first words. The two reads after it fail.
        nonlocal reads
        reads += pressed
        if pressed and reads <= 2:
            raise RuntimeError("the row of thread th_1 could not be read")
        return pressed

    # With a rubric a finished answer is read by a judge: one more model call.
    loop = LoopSettings(rubric="The reply names sixty words.", max_rounds=1)
    req = TurnRequest("t1", "r1", SETTINGS, [], user_turn="Say sixty words.", loop=loop)
    ports = KernelPorts(
        model=model_on(model),
        tools=StoppedDuringTheFirstCall(),
        knowledge=FixedKnowledge([]),
        stop=stopped,
        stop_every_s=EVERY_PIECE,
    )
    events: list[Any] = []
    with capture_logs() as logged:
        async for event in run_turn(req, ports):
            events.append(event)
            pressed = pressed or isinstance(event, TextDelta)
    result = cast(TurnFinished, events[-1]).result

    assert (result.status, result.stop_reason) == ("completed", "cancelled"), (result.stop_reason, result.error)
    assert result.text and SIXTY_WORDS.startswith(result.text) and result.text != SIXTY_WORDS, result.text
    assert result.text == "".join(e.delta for e in events if isinstance(e, TextDelta)), "what was shown is kept"
    assert len(calls) == 1, f"a model call was made after Stop: {calls}"
    warned = [line for line in logged if line["log_level"] == "warning"]
    told = {"event": "agent.stop_read.failed", "error": "RuntimeError", "log_level": "warning"}
    assert warned == [told], f"one line a reply, with the kind of error alone: {warned}"


async def test_a_stop_read_that_never_answers_holds_nothing_and_is_the_only_one_out() -> None:
    answers = asyncio.Event()
    readers: list[Any] = []

    async def stopped() -> bool:
        readers.append(asyncio.current_task())
        if len(readers) > 1:  # the first is asked before the model call; the others while the answer is written
            await answers.wait()
        return False

    req = TurnRequest("t1", "r1", SETTINGS, [], user_turn="Say sixty words.")
    ports = KernelPorts(
        model=model_on(lambda messages, tools: WRITTEN),
        tools=StoppedDuringTheFirstCall(),
        knowledge=FixedKnowledge([]),
        stop=stopped,
        stop_every_s=EVERY_PIECE,
    )
    try:
        events = [e async for e in run_turn(req, ports)]
    finally:
        answers.set()
    result = cast(TurnFinished, events[-1]).result

    assert (result.stop_reason, result.text) == ("final", SIXTY_WORDS), (result.stop_reason, result.error)
    assert len(readers) == 2, f"{len(readers) - 1} reads were made while the answer was written"
    assert readers[1] is not asyncio.current_task(), "the read runs in the reply's own task, on its connection"


@pytest.mark.parametrize("ended", ["cancelled", "deadline"])
async def test_a_reply_ended_in_a_later_answer_reports_what_its_calls_spent_and_the_change_it_left_unsent(
    ended: str,
) -> None:
    in_time = ended == "cancelled"
    model, sent = in_turn(HELD, PLANNED, WRITTEN if in_time else Reply(SIXTY_WORDS, over=10))
    pressed = False

    async def stopped() -> bool:
        return pressed

    limit = 120.0 if in_time else 1.5
    req = TurnRequest("t1", "r1", LOOP_SETTINGS, [HOLD], user_turn="Hold wire W-88213", deadline_seconds=limit)
    ports = KernelPorts(
        model=model,
        tools=StoppedDuringTheFirstCall(),
        knowledge=FixedKnowledge([]),
        stop=stopped,
        stop_every_s=EVERY_PIECE,
    )
    events: list[Any] = []
    async for event in run_turn(req, ports):
        events.append(event)
        pressed = pressed or (in_time and isinstance(event, TextDelta))
    result = cast(TurnFinished, events[-1]).result

    assert (result.stop_reason, len(sent)) == (ended, 3), (result.stop_reason, result.error)
    written, said, rest = result.text.partition(f"\n\n{NOT_SENT}")
    assert SIXTY_WORDS.startswith(written) and said and not rest, result.text
    # Two finished calls of 10 and 5 tokens; the third was cut off, so it counts as a call and its tokens are unknown.
    spent = (result.usage.requests, result.usage.input_tokens, result.usage.output_tokens)
    assert spent == (3, 20, 10), spent


async def test_a_guarded_reply_stopped_while_its_answer_is_written_shows_and_keeps_none_of_its_words() -> None:
    rule = Guardrail("gr_1", 2, "No investment advice", ("investment advice",), "I can't give investment advice.")
    settings = AgentSettings("ag_teller", 1, [PromptFragment("You help bankers.")], "m", guardrails=[rule])
    answered: list[str] = []

    def model(messages: list[Json], tools: list[Json]) -> Answer:
        if last_user_text(messages).startswith("Blocked topics:"):
            return Structured({"topic": "none"})
        answered.append(last_user_text(messages)[:40])
        return WRITTEN

    pressed = False

    async def stopped() -> bool:
        return pressed

    req = TurnRequest("t1", "r1", settings, [], user_turn="Say sixty words.")
    ports = KernelPorts(
        model=model_on(model),
        tools=StoppedDuringTheFirstCall(),
        knowledge=FixedKnowledge([]),
        stop=stopped,
        stop_every_s=EVERY_PIECE,
    )
    events: list[Any] = []
    async for event in run_turn(req, ports):
        events.append(event)
        pressed = pressed or isinstance(event, TextDelta)
    result = cast(TurnFinished, events[-1]).result
    texts = [e for e in events if isinstance(e, TextDelta | TextReplaced)]

    assert (result.status, result.stop_reason) == ("completed", "cancelled"), (result.stop_reason, result.error)
    assert isinstance(texts[0], TextDelta), "the answer was on screen when Stop was pressed"
    assert texts[-1] == TextReplaced(""), "the words no check read are taken off the screen"
    assert result.text == "", f"words no check read are kept in the reply: {result.text!r}"
    assert len(answered) == 1, answered


async def test_a_reply_stopped_while_a_call_meets_the_budget_ends_stopped_and_writes_no_closing_answer() -> None:
    systems = StoppedDuringTheFirstCall(ends=BudgetReachedError())
    requests: list[int] = []

    _, result = await stopped_turn(systems, one_call_a_step(requests))

    assert requests == [0], f"the model was asked again after Stop: {requests}"
    assert (result.status, result.stop_reason) == ("completed", "cancelled"), result
    assert result.text == "Looking it up.", result.text


async def test_a_reply_stopped_while_a_call_asks_for_an_approval_ends_stopped_and_waits_for_no_one() -> None:
    systems = StoppedDuringTheFirstCall(ends=ToolOutcome(False, None, needs_review="Over the team's limit."))
    requests: list[int] = []

    events, result = await stopped_turn(systems, one_call_a_step(requests))

    assert not [e for e in events if isinstance(e, Interrupted)], "the stopped reply asks nobody to approve"
    assert (result.status, result.stop_reason) == ("completed", "cancelled"), result
    assert requests == [0], requests


class Body(httpx2.AsyncByteStream):
    """An answer's body on the wire: how many pieces were read of it, whether its words are all out, and whether its
    reader closed it, which `close` may break. It tells no usage, as some models do not, so only the end mark follows
    the words. After `silent_after` pieces it sends no more, and stays open."""

    def __init__(self, pieces: httpx2.AsyncByteStream, silent_after: int | None = None) -> None:
        self.pieces = pieces
        self.silent_after = silent_after
        self.read = 0
        self.said = asyncio.Event()
        self.closed = False
        self.close = "ends"
        self.silent = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for piece in self.pieces:
            if self.read == self.silent_after:
                self.silent.set()
                await asyncio.Event().wait()
            self.read += 1
            if b"[DONE]" in piece:
                self.said.set()
                await asyncio.sleep(0.05)  # what runs beside the reply gets its turn before the answer's reader does
            if b'"choices": []' not in piece:
                yield piece

    async def aclose(self) -> None:
        self.closed = True
        if self.close == "fails":
            raise ConnectionResetError("The connection was lost.")
        if self.close == "hangs":
            await asyncio.Event().wait()


class Wire(ScriptedModel):
    """The scripted model, which keeps the body of its one answer."""

    body: Body
    silent_after: int | None = None

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await super().handle_async_request(request)
        response.stream = self.body = Body(cast(httpx2.AsyncByteStream, response.stream), self.silent_after)
        return response


@pytest.fixture
def no_collector() -> Iterator[None]:
    """The garbage collector closes what nobody holds any more, at a time nobody can tell."""
    gc.disable()
    yield
    gc.enable()


def on_the_wire(answer: Reply) -> tuple[Wire, ModelEndpoint]:
    def model(messages: list[Json], tools: list[Json]) -> Answer:
        # A guarded agent has the person's question checked before it answers.
        checks = last_user_text(messages).startswith("Blocked topics:")
        return Structured({"topic": "none"}) if checks else answer

    wire = Wire(model)
    http = httpx2.AsyncClient(transport=wire)
    return wire, ModelsServiceModels(SCRIPTED_URL, "mk_scripted", http_client=http).model_for("scripted")


async def test_a_stop_read_that_says_yes_after_the_last_piece_ends_the_reply_as_stopped() -> None:
    wire, model = on_the_wire(WRITTEN)

    async def stopped() -> bool:
        if not wire.requests:  # asked before the model call
            return False
        return await wire.body.said.wait()

    req = TurnRequest("t1", "r1", SETTINGS, [], user_turn="Say sixty words.")
    ports = KernelPorts(
        model=model,
        tools=StoppedDuringTheFirstCall(),
        knowledge=FixedKnowledge([]),
        stop=stopped,
        stop_every_s=EVERY_PIECE,
    )
    events = [e async for e in run_turn(req, ports)]
    result = cast(TurnFinished, events[-1]).result
    assert (result.stop_reason, result.text) == ("cancelled", SIXTY_WORDS), (result.stop_reason, result.error)


@pytest.mark.parametrize(
    ("left_by", "close"),
    [("a stop", "ends"), ("a stop", "fails"), ("a stop", "hangs"), ("its reader", "ends")],
)
async def test_a_reply_that_leaves_an_answer_early_ends_the_models_call_at_once(
    left_by: str, close: str, no_collector: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(driver, "CLOSE_WAIT_S", 0.05)
    wire, model = on_the_wire(WRITTEN)
    pressed = False
    read_at_the_yes = 0

    async def stopped() -> bool:
        nonlocal read_at_the_yes
        read_at_the_yes = wire.body.read if pressed else 0
        return pressed

    req = TurnRequest("t1", "r1", SETTINGS, [], user_turn="Say sixty words.")
    ports = KernelPorts(
        model=model,
        tools=StoppedDuringTheFirstCall(),
        knowledge=FixedKnowledge([]),
        stop=stopped,
        stop_every_s=EVERY_PIECE,
    )
    events = cast(Any, run_turn(req, ports))
    ended = None
    async with asyncio.timeout(5):
        async for event in events:
            if isinstance(event, TurnFinished):
                ended = (event.result.stop_reason, wire.body.closed)
            elif isinstance(event, TextDelta):
                wire.body.close = close
                pressed = left_by == "a stop"
                if left_by == "its reader":
                    break
    await events.aclose()

    assert wire.body.closed, f"the model still writes, {wire.body.read} pieces read"
    assert ended == (("cancelled", True) if left_by == "a stop" else None)
    if left_by == "a stop":
        # The piece that was on its way while the stop was read is the last one.
        assert wire.body.read <= read_at_the_yes + 1, (wire.body.read, read_at_the_yes)


@pytest.mark.parametrize(
    ("silent_after", "guarded"),
    [(0, False), (4, True)],
    ids=["before its first word", "after a guarded agent's words"],
)
async def test_a_stop_while_the_model_sends_nothing_ends_the_reply_with_what_it_wrote(
    silent_after: int, guarded: bool, no_collector: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stopping, "LOOK_S", 0)  # the stop is looked at on every turn of the event loop
    wire, model = on_the_wire(WRITTEN)
    wire.silent_after = silent_after

    async def stopped() -> bool:
        return bool(wire.requests) and wire.body.silent.is_set()

    settings = replace(SETTINGS, guardrails=[RULE] if guarded else [])
    req = TurnRequest("t1", "r1", settings, [], user_turn="Say sixty words.")
    ports = KernelPorts(
        model=model,
        tools=StoppedDuringTheFirstCall(),
        knowledge=FixedKnowledge([]),
        stop=stopped,
        stop_every_s=EVERY_PIECE,
    )
    events: list[Any] = []
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(3):
            async for event in run_turn(req, ports):
                events.append(event)

    assert isinstance(events[-1], TurnFinished), "the stopped reply still waits for the model's next piece"
    result = events[-1].result
    # The first piece names the speaker; the others carry seven characters each.
    written = SIXTY_WORDS[: 7 * max(0, silent_after - 1)].strip()
    kept, audited = ("", written) if guarded else (written, None)
    assert (result.status, result.stop_reason, result.text) == ("completed", "cancelled", kept), result
    assert ((result.retracted or "").strip() or None) == audited, "the audit record keeps the words taken back"
    texts = [e for e in events if isinstance(e, TextDelta | TextReplaced)]
    assert (texts[-1:] == [TextReplaced("")]) is guarded, "words no check passed leave the screen, others stay"
    assert wire.body.closed, "the model still writes"


HELD_WIRE = "The wire is on hold.\n\nok"  # its stray last word is what the end check has corrected
RULE = Guardrail("gr_1", 2, "No investment advice", ("investment advice",), "I can't give investment advice.")
# How the prompt of each call made after the answer is written begins.
AFTER = {
    "the judge": "Judge this check:",
    "the retry": "Your answer does not meet the bar",
    "the correction": "Your reply ",
    "the guardrail check": "Blocked topics:",
    "the answer without the topic": "Your answer touched a blocked topic",
    "the closing answer": "The budget for this conversation is spent",
}


@pytest.mark.parametrize(
    ("pressed_in", "still_runs", "close"),
    [
        ("the judge", True, "ends"),
        ("the guardrail check", True, "ends"),
        ("the judge", False, "ends"),
        ("the closing answer", True, "fails"),
    ],
    ids=["the judge", "the guardrail check", "between two calls", "a close that fails"],
)
async def test_a_stop_after_the_answer_is_written_ends_the_call_under_way_and_starts_no_other(
    pressed_in: str, still_runs: bool, close: str
) -> None:
    guarded = pressed_in == "the guardrail check"
    calls: list[str] = []
    cut: list[str] = []
    pressed = False

    async def model(messages: list[Json], tools: list[Json]) -> Answer:
        nonlocal pressed
        prompt = last_user_text(messages)
        # The check of the person's question comes before the answer.
        call = next((c for c, begins in AFTER.items() if prompt.startswith(begins)), "the answer")
        call = "the question's check" if call == "the guardrail check" and "What of" in prompt else call
        calls.append(call)
        if call == pressed_in:
            pressed = True
            try:
                await asyncio.sleep(0.5 if still_runs else 0)
            except asyncio.CancelledError:
                cut.append(call)
                if close == "fails":
                    raise ConnectionResetError("The connection was lost.") from None
                raise
        if call == "the judge":
            return Structured({"passed": pressed_in != "the judge", "reason": "It names no date."})
        if call in ("the question's check", "the guardrail check"):
            return Structured({"topic": "none" if call == "the question's check" else "investment advice"})
        if pressed_in == "the closing answer" and call == "the answer":
            return Reply("Looking it up.", [ToolCall("lookup", {"account": "CHQ-1"})])
        return HELD_WIRE

    async def stopped() -> bool:
        return pressed

    settings = replace(SETTINGS, end_check=True, guardrails=[RULE] if guarded else [])
    loop = LoopSettings(rubric="The reply names the wire and its date.", max_rounds=1)
    req = TurnRequest("t1", "r1", settings, [LOOKUP], user_turn="What of wire W-88213?", loop=loop)
    systems = OverBudget() if pressed_in == "the closing answer" else StoppedDuringTheFirstCall()
    ports = KernelPorts(
        model=model_on(model), tools=systems, knowledge=FixedKnowledge([]), stop=stopped, stop_every_s=0.01
    )
    events = [e async for e in run_turn(req, ports)]
    result = cast(TurnFinished, events[-1]).result

    assert (result.status, result.stop_reason) == ("completed", "cancelled"), (result.stop_reason, result.error, calls)
    assert calls[-1] == pressed_in, f"a call was made after Stop: {calls}"
    assert cut == ([pressed_in] if still_runs else []), "the call under way is closed"
    on_screen = "Looking it up." if pressed_in == "the closing answer" else HELD_WIRE
    assert result.text == ("" if guarded else on_screen), result.text
    texts = [e for e in events if isinstance(e, TextDelta | TextReplaced)]
    assert (texts[-1] == TextReplaced("")) is guarded, "words no check passed leave the screen, others stay"
