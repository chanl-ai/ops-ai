"""One test per kernel failure mode: wrong citations, a gated write that runs before approval, a resume that runs
different input or a new key, a rejection the model never hears, and assembly errors reaching the model."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import pytest

from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.events import CitationsReady, KernelEvent, TextDelta, ToolOutput, TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import Answer, Reply, ToolCall, tool_names
from ops_agent_kernel.types import (
    MAX_BUILTIN_CALLS,
    AgentSettings,
    ApprovedCall,
    LoopSettings,
    Passage,
    PromptFragment,
    RanCall,
    Resume,
    TokenUsage,
    ToolGrant,
    TurnRequest,
    TurnResult,
)
from ops_agents.graphs.common import interrupt_from_state, interrupt_to_state
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.ids import input_hash
from tests.conftest import looping_model, model_on, scripted, scripted_model

HOLD = ToolGrant(
    "place_wire_hold",
    "Payments Hub",
    "Hold a wire",
    "write",
    {
        "type": "object",
        "properties": {"wireId": {"type": "string"}, "hours": {"type": "integer"}, "reason": {"type": "string"}},
    },
)
SETTINGS = AgentSettings("ag_fraud", 7, [PromptFragment("You help Fraud Operations.")], "test-model")
SINGLE = LoopSettings(kind="single")
LIMITS = Passage(
    "doc_wire_limits",
    "Wire Transfer Policy",
    "4.2 Daily limits",
    "v6",
    "Personal daily wire limit $25,000.",
    "kb_people",
)
HOLDS = Passage(
    "doc_wire_holds", "Wire Transfer Policy", "5.1 New-payee holds", "v6", "New payee wires held 24 hours.", "kb_people"
)


def first_step(messages: list[Json]) -> bool:
    """Whether a request is the turn's first: no tool has answered yet."""
    return not any(m.get("role") == "tool" for m in messages)


class RecordingTools:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], str, str | None]] = []

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.calls.append((tool, arguments, key, approval_token))
        return ToolOutcome(True, {"status": "completed", "reference": "NB-1"})


class FixedKnowledge:
    def __init__(self, passages: list[Passage]) -> None:
        self.passages = passages

    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
        return self.passages


async def run(req: TurnRequest, ports: KernelPorts) -> tuple[list[KernelEvent], TurnResult]:
    events = [e async for e in run_turn(req, ports)]
    last = events[-1]
    assert isinstance(last, TurnFinished)
    return events, last.result


def ports(tools: RecordingTools, passages: list[Passage] | None = None) -> KernelPorts:
    return KernelPorts(model=scripted_model(), tools=tools, knowledge=FixedKnowledge(passages or []))


async def test_a_reply_that_says_it_cannot_answer_cites_nothing_though_it_ends_in_a_marker() -> None:
    said = "The knowledge provided does not specify who runs the ticket handling service [1]."
    endpoint = model_on(lambda messages, tools: Reply(said, []))
    req = TurnRequest("t1", "th1", SETTINGS, [], user_turn="Who runs ticket handling?", kb_ids=["kb_people"])
    events, result = await run(
        req, KernelPorts(model=endpoint, tools=RecordingTools(), knowledge=FixedKnowledge([LIMITS]))
    )
    assert result.citations == [] and "[1]" not in result.text, (result.citations, result.text)
    assert not any(isinstance(e, CitationsReady) for e in events)


@pytest.mark.parametrize("asks", ["", " Which portal do you mean?"], ids=["no question", "a question back"])
async def test_a_refusal_keeps_only_what_is_not_found_and_what_it_asks(asks: str) -> None:
    said = (
        "The knowledge base does not say who approves refunds on the new billing portal [1]. "
        f"It notes that refunds move to the event queue in March, approved by Dana Whitfield.{asks}"
    )
    endpoint = model_on(lambda messages, tools: Reply(said, []))
    req = TurnRequest("t1", "th1", SETTINGS, [], user_turn="Who approves refunds?", kb_ids=["kb_people"])
    _, result = await run(req, KernelPorts(model=endpoint, tools=RecordingTools(), knowledge=FixedKnowledge([LIMITS])))
    missing = "The knowledge base does not say who approves refunds on the new billing portal."
    assert result.text == f"{missing}{asks}", result.text


@pytest.mark.parametrize(
    "said",
    ["The policy does not cover flood damage [1].", "The daily limit does not cover wires sent abroad [1]."],
)
async def test_a_negative_fact_about_the_world_keeps_its_citation(said: str) -> None:
    endpoint = model_on(lambda messages, tools: Reply(said, []))
    req = TurnRequest("t1", "th1", SETTINGS, [], user_turn="What does it cover?", kb_ids=["kb_people"])
    _, result = await run(req, KernelPorts(model=endpoint, tools=RecordingTools(), knowledge=FixedKnowledge([LIMITS])))
    assert [c.n for c in result.citations] == [1] and result.text == said, (result.citations, result.text)


async def test_only_cited_passages_become_citations() -> None:
    req = TurnRequest("t1", "th1", SETTINGS, [], user_turn="What is the daily wire limit?", kb_ids=["kb_people"])
    events, result = await run(req, ports(RecordingTools(), [LIMITS, HOLDS]))
    assert result.status == "completed"
    assert [c.n for c in result.citations] == [1]
    assert result.citations[0].passage.document_id == "doc_wire_limits"
    assert any(isinstance(e, CitationsReady) for e in events)


async def test_gated_write_ends_turn_without_running() -> None:
    tools = RecordingTools()
    req = TurnRequest("t1", "th1", SETTINGS, [HOLD], user_turn="Hold wire W-88213")
    _, result = await run(req, ports(tools))
    assert result.status == "interrupted"
    assert tools.calls == []
    # Two calls: one refused for want of a plan, then the plan with the call.
    assert result.usage == TokenUsage(input_tokens=20, output_tokens=10, requests=2), "what it spent before the pause"
    assert result.interrupt is not None
    pending = result.interrupt.pending_call
    assert pending.input["wireId"] == "W-88213"
    assert pending.input_hash == input_hash(pending.input)
    assert pending.key.startswith("th1:t1:")


async def test_a_write_declared_to_run_at_once_runs_without_a_pause() -> None:
    # open_case's case: a write the gateway registry lets run without approval is called, token-less, in the turn.
    tools = RecordingTools()
    at_once = replace(HOLD, requires_approval=False)
    req = TurnRequest("t1", "th1", SETTINGS, [at_once], user_turn="Hold wire W-88213")
    _, result = await run(req, ports(tools))
    assert result.status == "completed" and result.interrupt is None
    assert [(tool, token) for tool, _, _, token in tools.calls] == [("place_wire_hold", None)]


async def test_approved_resume_runs_stored_input_once_with_same_key() -> None:
    tools = RecordingTools()
    _, first = await run(TurnRequest("t1", "th1", SETTINGS, [HOLD], user_turn="Hold wire W-88213"), ports(tools))
    assert first.interrupt is not None
    resume = Resume(first.interrupt, "approved", approval_token="tok")
    _, result = await run(TurnRequest("t2", "th1", SETTINGS, [HOLD], resume=resume), ports(tools))
    assert result.status == "completed"
    assert tools.calls == [
        ("place_wire_hold", first.interrupt.pending_call.input, first.interrupt.pending_call.key, "tok")
    ]
    assert "hold is in place" in result.text


async def test_a_turn_run_again_with_its_write_approved_sends_only_that_write_with_its_token() -> None:
    # A workflow step has no stored history to resume: it runs the same turn again with the write a reviewer approved.
    asked = TurnRequest("t1", "th1", SETTINGS, [HOLD], user_turn="Hold wire W-88213")
    tools = RecordingTools()
    _, first = await run(asked, ports(tools))
    assert first.interrupt is not None
    held = first.interrupt.pending_call
    other = ApprovedCall(held.key, input_hash({"wireId": "W-1"}), "tok")
    _, again = await run(replace(asked, approved_calls=[other]), ports(tools))
    assert (again.status, tools.calls) == ("interrupted", []), "a write with another input ran on its approval"
    approved = ApprovedCall(held.key, held.input_hash, "tok")
    _, done = await run(replace(asked, approved_calls=[approved]), ports(tools))
    assert done.status == "completed", done
    assert tools.calls == [("place_wire_hold", held.input, held.key, "tok")]


async def test_rejected_resume_tells_model_and_runs_nothing() -> None:
    tools = RecordingTools()
    _, first = await run(TurnRequest("t1", "th1", SETTINGS, [HOLD], user_turn="Hold wire W-88213"), ports(tools))
    assert first.interrupt is not None
    resume = Resume(first.interrupt, "rejected", reason="Customer confirmed the payee")
    _, result = await run(TurnRequest("t2", "th1", SETTINGS, [HOLD], resume=resume), ports(tools))
    assert tools.calls == []
    assert "rejected" in result.text


async def test_unknown_variable_fails_before_any_model_call() -> None:
    settings = AgentSettings("ag", 1, [PromptFragment("Customer {customer.first_name}", stable=False)], "m")
    _, result = await run(TurnRequest("t1", "th1", settings, [], user_turn="hi"), ports(RecordingTools()))
    assert result.status == "failed"
    assert result.error is not None and "customer.first_name" in result.error


async def test_present_puts_a_shaped_part_on_the_call_without_any_port() -> None:
    """The model returns a comparison as rows; the record carries the part, no tool port is called."""
    tools = RecordingTools()
    rows = [{"product": "Savings Plus", "rate": 3.1}, {"product": "Money Market", "rate": 3.65}]
    ask = f"call present {json.dumps({'shape': 'rows', 'data': rows, 'hint': {'title': 'Compared'}})}"
    req = TurnRequest("t1", "th1", SETTINGS, [], user_turn=ask)
    events, result = await run(req, ports(tools))
    assert tools.calls == [], "present reads nothing and runs through no port"
    (rec,) = result.tool_calls
    assert (rec.tool, rec.server, rec.status) == ("present", "kernel", "ok")
    assert rec.view == {
        "part": {"type": "widget", "id": "", "shape": "rows", "data": rows, "hint": {"title": "Compared"}}
    }
    assert any(isinstance(e, ToolOutput) and e.call.view for e in events)


async def test_present_refuses_a_malformed_part_as_a_tool_error() -> None:
    ask = f"call present {json.dumps({'shape': 'metric', 'data': {'value': 'ten'}})}"
    _, result = await run(TurnRequest("t1", "th1", SETTINGS, [], user_turn=ask), ports(RecordingTools()))
    (rec,) = result.tool_calls
    assert rec.status == "error" and rec.view is None and "label" in str(rec.output)


async def test_an_agent_with_no_tool_calls_can_still_present() -> None:
    """The branch policy agent has max_tool_calls 0: its answer as a widget is not a call to a system, so it is not
    refused by that budget (uc-079's empty reply)."""
    rows = [{"limit": "ATM withdrawal, per day", "amount": "1,000"}]
    ask = f"call present {json.dumps({'shape': 'rows', 'data': rows})}"
    no_calls = AgentSettings("ag_policy", 1, [PromptFragment("You answer from the manual.")], "test-model", 0)
    _, result = await run(TurnRequest("t1", "th1", no_calls, [], user_turn=ask), ports(RecordingTools()))
    assert result.stop_reason == "final", result
    assert [(r.tool, r.status) for r in result.tool_calls] == [("present", "ok")]


async def test_a_turn_stopped_at_the_tool_budget_says_so() -> None:
    """A granted call past the budget stops the turn; the reply says why instead of being empty."""
    tools = RecordingTools()
    ask = 'call place_wire_hold {"wireId": "W-1", "hours": 24, "reason": "x"}'
    no_calls = AgentSettings("ag_fraud", 7, [PromptFragment("You help Fraud Operations.")], "test-model", 0)
    read = ToolGrant("place_wire_hold", "Payments Hub", "Hold a wire", "read", HOLD.input_schema)
    _, result = await run(TurnRequest("t1", "th1", no_calls, [read], user_turn=ask), ports(tools))
    assert result.stop_reason == "max_tool_calls" and tools.calls == [], result
    assert "most tool calls" in result.text


async def test_a_turn_stopped_at_the_step_limit_says_so_not_the_tool_budget() -> None:
    """The step limit raises the library's UsageLimitExceeded too; it was reported as "most tool calls"."""
    steps = AgentSettings("ag_policy", 1, [PromptFragment("You answer from the manual.")], "test-model", 0, 3)
    req = TurnRequest("t1", "th1", steps, [], user_turn="What is the daily ATM withdrawal limit?")
    _, result = await run(req, KernelPorts(model=looping_model(), tools=RecordingTools(), knowledge=FixedKnowledge([])))
    assert result.status == "completed" and result.stop_reason == "max_steps", result
    assert "step limit" in result.text and "most tool calls" not in result.text
    assert result.usage == TokenUsage(input_tokens=30, output_tokens=15, requests=3), "what it spent before the limit"


async def test_an_agent_capped_at_one_model_call_a_reply_is_offered_no_tool_and_answers_in_text() -> None:
    """One model call a reply leaves none to read a tool's result, so the only step offers no tool: the reply is the
    model's own text, never a call followed by the bare step-limit notice."""
    tools = RecordingTools()
    ask = 'call place_wire_hold {"wireId": "W-1", "hours": 24, "reason": "x"}'
    one = AgentSettings("ag_fraud", 7, [PromptFragment("You help Fraud Operations.")], "test-model", max_steps=1)
    read = ToolGrant("place_wire_hold", "Payments Hub", "Hold a wire", "read", HOLD.input_schema)
    _, result = await run(TurnRequest("t1", "th1", one, [read], user_turn=ask), ports(tools))
    assert (result.stop_reason, tools.calls) == ("final", []), result
    assert result.text and "step limit" not in result.text, result.text


def at_once_model(tool: str, args: dict[str, Any], count: int) -> ModelEndpoint:
    """A model whose first response calls `tool` `count` times at once and whose next answers in text: an agent asked
    to do more things together than the cap allows, which reaches for one kernel tool once per thing."""

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        if not first_step(messages):
            return "Here is what I found."
        return Reply(tool_calls=[ToolCall(tool, args, id=f"c{i}") for i in range(count)])

    return model_on(script)


async def test_kernel_tools_called_together_past_their_cap_are_refused_and_the_turn_goes_on_to_answer() -> None:
    """Calls made in one model response past a kernel-tool cap are each told to answer in text; the turn ends only
    when the model calls again after reading that. It ended the reply at once, with the step-limit notice, after one
    model call: the model had not yet been told anything."""
    for tool, args, settings in (
        ("search_tools", {"query": "dispute"}, SETTINGS),
        (
            "present",
            {"shape": "rows", "data": [{"limit": "ATM", "amount": "1,000"}]},
            replace(SETTINGS, widgets_per_turn=1),
        ),
    ):
        req = TurnRequest("t1", "th1", settings, [], user_turn="Ask for one more than the cap allows.")
        calls = MAX_BUILTIN_CALLS + 1
        model = KernelPorts(
            model=at_once_model(tool, args, calls), tools=RecordingTools(), knowledge=FixedKnowledge([])
        )
        _, result = await run(req, model)
        assert result.stop_reason == "final" and "step limit" not in result.text, (tool, result.text)
        assert "Here is what I found." in result.text, (tool, result.text)
        refused = [r for r in result.tool_calls if r.status == "error"]
        assert refused and all("answer in text" in str(r.output) for r in refused), (tool, [r.output for r in refused])


async def test_a_reply_cut_short_after_some_text_says_so() -> None:
    steps = AgentSettings("ag_policy", 1, [PromptFragment("You answer from the manual.")], "test-model", 0, 3)
    req = TurnRequest("t1", "th1", steps, [], user_turn="What is the daily ATM withdrawal limit?")
    model = looping_model(text="The daily ATM limit is 1,000. ")
    events, result = await run(req, KernelPorts(model=model, tools=RecordingTools(), knowledge=FixedKnowledge([])))
    assert result.text.startswith("The daily ATM limit is 1,000.")
    assert result.text.endswith("(Reply cut short: the agent reached its step limit for one reply.)"), result.text
    assert isinstance(events[-2], TextDelta) or any(isinstance(e, TextDelta) and "cut short" in e.delta for e in events)


def repeating_model(tool: str, args: dict[str, Any]) -> ModelEndpoint:
    """A model that calls `tool` with the same `args` for as long as it is offered, then answers from what it has: the
    staging summary turn that called "Get human task" five times and never wrote the summary."""

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        return Reply(tool_calls=[ToolCall(tool, args)]) if tool in tool_names(tools) else ANSWERED

    return model_on(script)


ANSWERED = "Two tasks wait for you this week."
TASK = ToolGrant("get_human_task", "Ops AI", "Get a human task", "read", {"type": "object", "properties": {}})


async def test_an_identical_call_runs_once_and_the_reply_answers_from_it() -> None:
    tools = RecordingTools()
    settings = replace(SETTINGS, max_tool_calls=5)
    req = TurnRequest("t1", "th1", settings, [TASK], user_turn="Give me a summary of what is waiting for me")
    model = repeating_model("get_human_task", {"taskId": "REV-1"})
    _, result = await run(req, KernelPorts(model=model, tools=tools, knowledge=FixedKnowledge([])))
    assert len(tools.calls) == 1, tools.calls
    assert result.stop_reason == "final" and result.text == ANSWERED, result
    assert all(r.status != "running" for r in result.tool_calls), result.tool_calls


async def test_every_open_tool_card_closes_when_the_tool_budget_ends_the_turn() -> None:
    tools = RecordingTools()
    settings = replace(SETTINGS, max_tool_calls=0)
    req = TurnRequest("t1", "th1", settings, [TASK], user_turn="Give me a summary of what is waiting for me")
    model = repeating_model("get_human_task", {"taskId": "REV-1"})
    events, result = await run(req, KernelPorts(model=model, tools=tools, knowledge=FixedKnowledge([])))
    assert result.stop_reason == "max_tool_calls", result
    assert result.tool_calls and all(r.status == "error" for r in result.tool_calls), result.tool_calls
    closed = {e.call.tool_call_id for e in events if isinstance(e, ToolOutput)}
    assert closed == {r.tool_call_id for r in result.tool_calls}, closed


class ReviewFirst(RecordingTools):
    """The gateway's check before sending: a write without an approval waits for a person, with the reason."""

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.calls.append((tool, arguments, key, approval_token))
        if approval_token is None:
            return ToolOutcome(False, "needs a person", needs_review="It promises a refund, which the policy forbids.")
        return ToolOutcome(True, {"status": "completed", "reference": "NB-1"})


async def test_a_write_the_gateway_sends_for_review_pauses_with_the_reason_and_runs_once_approved() -> None:
    tools = ReviewFirst()
    at_once = replace(HOLD, requires_approval=False)
    _, first = await run(TurnRequest("t1", "th1", SETTINGS, [at_once], user_turn="Hold wire W-88213"), ports(tools))
    assert first.status == "interrupted" and first.interrupt is not None, first
    assert first.interrupt.needed.endswith("It promises a refund, which the policy forbids."), first.interrupt.needed
    resume = Resume(first.interrupt, "approved", approval_token="tok")
    _, result = await run(TurnRequest("t2", "th1", SETTINGS, [at_once], resume=resume), ports(tools))
    assert result.status == "completed", result
    assert [token for *_, token in tools.calls] == [None, "tok"]


async def test_the_same_call_twice_in_one_step_reaches_the_system_once() -> None:
    # A live turn read one case twice: the library runs a step's calls together, so the repeat was not seen as one.
    class SlowTools(RecordingTools):
        """Answers after a moment, as a real system does, so the step's two calls overlap."""

        async def execute(
            self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
        ) -> ToolOutcome:
            await asyncio.sleep(0.01)
            return await super().execute(tool, arguments, key=key, approval_token=approval_token)

    tools = SlowTools()

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        if "get_human_task" in tool_names(tools) and first_step(messages):
            return Reply(tool_calls=[ToolCall("get_human_task", {"taskId": "REV-1"}, id=f"c{i}") for i in (1, 2)])
        return ANSWERED

    req = TurnRequest("t1", "th1", replace(SETTINGS, max_tool_calls=5), [TASK], user_turn="What is REV-1?")
    _, result = await run(
        req,
        KernelPorts(model=model_on(script), tools=tools, knowledge=FixedKnowledge([])),
    )
    assert len(tools.calls) == 1, tools.calls
    first, second = result.tool_calls
    assert second.output == {"repeatOf": first.tool_call_id}, result.tool_calls


def reading_model(reads: int) -> ModelEndpoint:
    """A model that makes `reads` reads in one step, then answers from the results it got."""

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        if first_step(messages):
            return Reply(tool_calls=[ToolCall("get_human_task", {"taskId": f"REV-{i}"}) for i in range(reads)])
        return ANSWERED

    return model_on(script)


async def test_reads_past_the_tool_budget_are_told_to_stop_and_the_reply_answers_from_the_rest() -> None:
    # A prep turn made six reads in one step under a cap of four and ended with "I reached the most tool calls",
    # throwing away the four reads that had succeeded.
    tools = RecordingTools()
    req = TurnRequest(
        "t1", "th1", replace(SETTINGS, max_tool_calls=2), [TASK], user_turn="Give me a summary of what waits"
    )
    _, result = await run(req, KernelPorts(model=reading_model(3), tools=tools, knowledge=FixedKnowledge([])))
    assert len(tools.calls) == 2, tools.calls
    assert result.stop_reason == "final" and result.text == ANSWERED, result
    assert sorted(r.status for r in result.tool_calls) == ["error", "ok", "ok"], result.tool_calls


SEARCH = ToolGrant(
    "search_knowledge",
    "Knowledge bases",
    "Search knowledge bases",
    "read",
    {"type": "object", "properties": {"query": {"type": "string"}, "collections": {"type": "array"}}},
)


def searching_model(collections: list[str]) -> ModelEndpoint:
    """A model that searches knowledge once, naming `collections`, then answers."""
    args: Json = {"query": "wire limits", "collections": list[JsonValue](collections)}

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        return Reply(tool_calls=[ToolCall("search_knowledge", args, id="s1")]) if first_step(messages) else ANSWERED

    return model_on(script)


async def searched(collections: list[str], kb_ids: list[str], *, all_team: bool = False) -> RecordingTools:
    tools = RecordingTools()
    req = TurnRequest(
        "t1", "th1", SETTINGS, [SEARCH], user_turn="What is my wire limit?", kb_ids=kb_ids, all_team_knowledge=all_team
    )
    model = searching_model(collections)
    await run(req, KernelPorts(model=model, tools=tools, knowledge=FixedKnowledge([])))
    return tools


async def test_an_agent_searches_only_its_own_knowledge_bases_unless_it_may_search_the_teams() -> None:
    """The tool searches every base of the team when no collection is named, so a model naming another base, or
    none, would read knowledge the agent was never given."""
    other = await searched(["kb_hr_private"], ["kb_people"])
    assert [a["collections"] for _, a, _, _ in other.calls] == [["kb_people"]]
    none_named = await searched([], ["kb_people", "kb_wires"])
    assert [a["collections"] for _, a, _, _ in none_named.calls] == [["kb_people", "kb_wires"]]
    one_of_its_own = await searched(["kb_wires"], ["kb_people", "kb_wires"])
    assert [a["collections"] for _, a, _, _ in one_of_its_own.calls] == [["kb_wires"]]
    no_bases = await searched([], [])
    assert no_bases.calls == [], "an agent with no bases never reaches the tool"
    team = await searched([], [], all_team=True)
    assert [a.get("allTeamKnowledgeBases") for _, a, _, _ in team.calls] == [True]


def counted(said: list[list[Json]]) -> ModelEndpoint:
    """The conftest script, with each request's messages kept in `said`."""

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        said.append(messages)
        return scripted(messages, tools)

    return model_on(script)


def ports_on(model: ModelEndpoint, tools: RecordingTools) -> KernelPorts:
    return KernelPorts(model=model, tools=tools, knowledge=FixedKnowledge([]))


async def test_a_resume_in_a_fresh_kernel_repeats_no_model_call() -> None:
    before: list[list[Json]] = []
    paused_tools = RecordingTools()
    # A single-step agent: the pause comes on the first model step, with no plan before it.
    req = TurnRequest("t1", "th1", SETTINGS, [HOLD], user_turn="Hold wire W-88213", loop=SINGLE)
    _, first = await run(req, ports_on(counted(before), paused_tools))
    assert first.interrupt is not None and len(before) == 1, first
    assert paused_tools.calls == [], "the write ran before a person approved it"
    # What another server reads: the checkpoint's JSON, with new ports, a new transport and new tools.
    stored = interrupt_from_state(json.loads(json.dumps(interrupt_to_state(first.interrupt))))
    after: list[list[Json]] = []
    tools = RecordingTools()
    resume = Resume(stored, "approved", approval_token="tok")
    _, result = await run(
        TurnRequest("t2", "th1", SETTINGS, [HOLD], resume=resume, loop=SINGLE), ports_on(counted(after), tools)
    )
    assert result.status == "completed", result
    assert [(tool, token) for tool, _, _, token in tools.calls] == [("place_wire_hold", "tok")]
    assert len(after) == 1, f"the resume asked the model {len(after)} times"
    assert any(m.get("role") == "tool" for m in after[0]), "the resume asked the model the paused step again"


@pytest.mark.parametrize(
    "same", ["key", "input"], ids=["matched by its key", "matched by its tool and input under another key"]
)
async def test_a_turn_run_again_after_its_review_answers_the_write_it_sent_before_the_pause(same: str) -> None:
    # The step's turn sends a write that needs no approval, then stops at a held one. Run again with the held write
    # approved and the model's replay gone (new call ids), the first write is answered from its record, not resent.
    note = replace(HOLD, name="note_case", description="Note the case", requires_approval=False)

    def model(fresh: str) -> Any:
        def script(messages: list[Json], tools: list[Json]) -> Answer:
            answered = sum(1 for m in messages if m.get("role") == "tool")
            if answered == 0:
                return Reply(tool_calls=[ToolCall("note_case", {"text": "Holding W-1"}, id=f"{fresh}-1")])
            if answered == 1:
                return Reply(tool_calls=[ToolCall("place_wire_hold", {"wireId": "W-1"}, id=f"{fresh}-2")])
            return "The hold is in place."

        return model_on(script)

    tools = RecordingTools()
    asked = TurnRequest("run1:step:1", "th1", SETTINGS, [note, HOLD], user_turn="Hold wire W-1", loop=SINGLE)
    _, first = await run(asked, KernelPorts(model=model("a"), tools=tools, knowledge=FixedKnowledge([])))
    assert first.interrupt is not None
    gated = first.interrupt.pending_call
    sent = [r for r in first.tool_calls if r.tool == "note_case" and r.status == "ok"]
    ran = [
        RanCall(r.key if same == "key" else "other-key", r.tool, r.input_hash if same == "input" else "x", r.output)
        for r in sent
    ]
    again = replace(asked, approved_calls=[ApprovedCall(gated.key, gated.input_hash, "tok")], ran_calls=ran)
    _, done = await run(again, KernelPorts(model=model("b"), tools=tools, knowledge=FixedKnowledge([])))
    assert done.status == "completed", done
    assert [c[0] for c in tools.calls] == ["note_case", "place_wire_hold"], "a write sent before the pause ran again"


async def test_a_turn_run_again_after_its_review_checks_the_app_and_sends_the_approved_write() -> None:
    # The step reads the wire, notes it, reads it again to check, then stops at a held write. Run again with that write
    # approved, the note is answered from its record, and the check after it still reaches the app.
    look = replace(HOLD, name="get_wire", description="Read a wire", access="read", requires_approval=False)
    note = replace(HOLD, name="note_case", description="Note the case", requires_approval=False)
    steps: list[tuple[str, Json]] = [
        ("get_wire", {"wireId": "W-1"}),
        ("note_case", {"reason": "Holding W-1"}),
        ("get_wire", {"wireId": "W-1"}),
        ("place_wire_hold", {"wireId": "W-1"}),
    ]

    def model(fresh: str) -> ModelEndpoint:
        def script(messages: list[Json], tools: list[Json]) -> Answer:
            answered = sum(1 for m in messages if m.get("role") == "tool")
            if answered == len(steps) or steps[answered][0] not in tool_names(tools):
                return "Done with what I was offered."
            tool, arguments = steps[answered]
            return Reply(tool_calls=[ToolCall(tool, arguments, id=f"{fresh}-{answered}")])

        return model_on(script)

    before, after = RecordingTools(), RecordingTools()
    asked = TurnRequest("run1:step:1", "th1", SETTINGS, [look, note, HOLD], user_turn="Hold wire W-1", loop=SINGLE)
    _, first = await run(asked, ports_on(model("a"), before))
    assert first.interrupt is not None and [c[0] for c in before.calls] == ["get_wire", "note_case", "get_wire"], first
    gated = first.interrupt.pending_call
    ran = [RanCall(r.key, r.tool, r.input_hash, r.output) for r in first.tool_calls if r.tool == "note_case"]
    again = replace(asked, approved_calls=[ApprovedCall(gated.key, gated.input_hash, "tok")], ran_calls=ran)
    _, done = await run(again, ports_on(model("b"), after))
    assert [(c[0], c[3]) for c in after.calls] == [("get_wire", None), ("get_wire", None), ("place_wire_hold", "tok")]
    assert done.status == "completed", done


async def test_a_write_answered_from_its_record_is_not_refused_by_a_spent_tool_budget() -> None:
    # On the rerun the agent reads first, spending its one call, then repeats the note it sent before the pause: the
    # note reaches no system, so the spent budget must not refuse it.
    note = replace(HOLD, name="note_case", description="Note the case", requires_approval=False)

    def first(messages: list[Json], tools: list[Json]) -> Answer:
        if not any(m.get("role") == "tool" for m in messages):
            return Reply(tool_calls=[ToolCall("note_case", {"text": "Holding W-1"}, id="a-1")])
        return Reply(tool_calls=[ToolCall("place_wire_hold", {"wireId": "W-1"}, id="a-2")])

    def again(messages: list[Json], tools: list[Json]) -> Answer:
        answered = sum(1 for m in messages if m.get("role") == "tool")
        if answered == 0:
            return Reply(tool_calls=[ToolCall("get_human_task", {}, id="b-1")])
        if answered == 1:
            return Reply(tool_calls=[ToolCall("note_case", {"text": "Holding W-1"}, id="b-2")])
        return "Noted."

    tools = RecordingTools()
    asked = TurnRequest("run1:step:1", "th1", SETTINGS, [note, HOLD, TASK], user_turn="Hold wire W-1", loop=SINGLE)
    _, paused = await run(asked, KernelPorts(model=model_on(first), tools=tools, knowledge=FixedKnowledge([])))
    assert paused.interrupt is not None
    ran = [RanCall(r.key, r.tool, r.input_hash, r.output) for r in paused.tool_calls if r.tool == "note_case"]
    capped = replace(asked, settings=replace(SETTINGS, max_tool_calls=1), ran_calls=ran)
    _, done = await run(capped, KernelPorts(model=model_on(again), tools=tools, knowledge=FixedKnowledge([])))
    noted = [r.status for r in done.tool_calls if r.tool == "note_case"]
    assert (done.status, noted) == ("completed", ["ok"]), (done.status, noted, done.text)
    assert [c[0] for c in tools.calls] == ["note_case", "get_human_task"], "the note was sent again"


class SearchingTools(RecordingTools):
    """search_knowledge answers one passage as tools-service returns it from kb-service, piece number included."""

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.calls.append((tool, arguments, key, approval_token))
        passage: Json = {
            "itemId": "itm_limits",
            "title": "Wire Transfer Policy",
            "section": "4.2 Daily limits",
            "version": "v6",
            "text": "The daily wire limit for a personal account is $25,000.",
            "knowledgeBase": "kb_people",
            "page": 2,
            "pieceNumber": 3,
        }
        return ToolOutcome(True, {"passages": [passage]})


async def test_a_passage_the_search_tool_found_is_cited_with_its_piece_number() -> None:
    def script(messages: list[Json], tools: list[Json]) -> Answer:
        if first_step(messages):
            return Reply(tool_calls=[ToolCall("search_knowledge", {"query": "wire limits"}, id="s1")])
        return "The daily limit is $25,000 [1]."

    req = TurnRequest("t1", "th1", SETTINGS, [SEARCH], user_turn="What is my wire limit?", kb_ids=["kb_people"])
    _, result = await run(
        req, KernelPorts(model=model_on(script), tools=SearchingTools(), knowledge=FixedKnowledge([]))
    )
    cited = [(c.n, c.passage.document_id, c.passage.page, c.passage.piece_number) for c in result.citations]
    assert cited == [(1, "itm_limits", 2, 3)], result.citations


class SearchFailsOnce:
    """search_knowledge that fails its first call, as a gateway or kb-service error does, then finds one PDF passage."""

    def __init__(self) -> None:
        self.calls = 0

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.calls += 1
        if self.calls == 1:
            return ToolOutcome(False, {"code": "upstream_unavailable", "message": "kb-service did not answer"})
        found = {"itemId": "itm_wire", "title": "Wire Transfer Policy", "section": "3 Limits", "page": 3}
        return ToolOutcome(True, {"passages": [{**found, "text": "The daily wire limit is $10,000.", "version": "v2"}]})


async def test_a_citation_after_a_failed_search_keeps_its_page_and_section() -> None:
    """The failed call's result takes no passage number, so the answer's [1] is the found passage, with its page."""

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        searches = sum(1 for m in messages if m.get("role") == "tool")
        if searches < 2:
            return Reply(tool_calls=[ToolCall("search_knowledge", {"query": "wire limit"}, id=f"s{searches}")])
        return "The daily wire limit is $10,000 [1]."

    tools = SearchFailsOnce()
    req = TurnRequest("t1", "th1", SETTINGS, [SEARCH], user_turn="What is my wire limit?", kb_ids=["kb_people"])
    _, result = await run(req, KernelPorts(model=model_on(script), tools=tools, knowledge=FixedKnowledge([])))
    assert tools.calls == 2, tools.calls
    cited = [(c.n, c.passage.document_id, c.passage.page, c.passage.section) for c in result.citations]
    assert cited == [(1, "itm_wire", 3, "3 Limits")], result
