"""The v2 compiler and its node wrapper on an in-memory checkpointer and journal, by failure mode: a run that does not
reach its review or end, a re-run that calls a recorded tool again, a dangling write sent twice, a failing read not
retried by its effects class, and an engine that reaches into ops_agents."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from ops_engine import default_registry
from ops_engine.compiler import NodeFailedError, WriteInDoubtError, channel, compile_definition
from ops_engine.definition import parse, validate
from ops_engine.journal import MemoryJournal, StepRow
from ops_engine.ports import Access, AgentRequest, AgentResult, EnginePorts, Faults, ToolResult

BASIC = parse((Path(__file__).parent / "fixtures" / "basic.yaml").read_text())
PAYLOAD = {"customerId": "C-1", "amount": 250}


class Killed(BaseException):
    """Stands in for SIGKILL: not an Exception, so nothing in the wrapper catches it."""


class FakeTools:
    def __init__(
        self,
        access: Access = "read",
        fail: int = 0,
        recorded: ToolResult | None = None,
        lost: BaseException | None = None,
    ) -> None:
        self.calls: list[str] = []
        self._access: Access = access
        self._fail, self.recorded, self._lost = fail, recorded, lost

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        self.calls.append(key)
        if self._lost is not None:
            # The gateway ran it, and the answer never came back: a kill or a timeout mid-write.
            lost, self._lost = self._lost, None
            self.recorded = ToolResult(True, {"ref": "H-1"})
            raise lost
        if self._fail:
            self._fail -= 1
            raise ConnectionError("gateway unreachable")
        return ToolResult(True, {"id": input.get("customer_id"), "name": "Ana"})

    async def access(self, operation: str) -> Access:
        return self._access

    async def mint(self, run_id: str, call: dict[str, Any], approval: dict[str, Any]) -> str | None:
        return None

    async def find(self, key: str, operation: str) -> ToolResult | None:
        return self.recorded if key in self.calls or (self.recorded is not None and not self.calls) else None


class FakeReviews:
    async def open(self, run_id: str, node_id: str, iteration: int, payload: dict[str, Any]) -> str:
        return f"{run_id}:{node_id}:{iteration}"


class KillAfter:
    def __init__(self, node: str) -> None:
        self.node, self.armed = node, True

    async def after_step(self, run_id: str, node_id: str, status: str) -> None:
        if self.armed and node_id == self.node:
            self.armed = False
            raise Killed


def config(run: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": run, "run_id": run, "lease_generation": 1}}


def build(
    tools: FakeTools, journal: MemoryJournal, saver: InMemorySaver, *, kill: str | None = None, lookup: bool = True
) -> Any:
    ports = EnginePorts(tools=tools, reviews=FakeReviews(), faults=Faults(ignore_recorded=not lookup))
    if kill:
        ports.hooks = KillAfter(kill)
    return compile_definition(BASIC, default_registry(), ports=ports, journal=journal, checkpointer=saver)


async def _no_wait(seconds: float) -> None:
    """Stands in for the wait between attempts."""


def test_the_basic_definition_passes_its_checks() -> None:
    assert validate(BASIC, default_registry()) == []


async def test_runs_to_the_review_and_ends_on_the_chosen_port() -> None:
    tools, journal, saver = FakeTools(), MemoryJournal(), InMemorySaver()
    g = build(tools, journal, saver)
    await g.ainvoke({"input": PAYLOAD}, config("r1"), durability="sync")
    state = await g.aget_state(config("r1"))
    assert state.interrupts and state.interrupts[0].value["review_id"] == "r1:review:1"
    await g.ainvoke(Command(resume={"decision": "approved", "by": "m"}), config("r1"), durability="sync")
    values = (await g.aget_state(config("r1"))).values
    assert values[channel("approved")]["out"]["outcome"] == "approved"
    assert values[channel("review")]["port"] == "approve"
    assert values[channel("lookup")]["out"] == {"id": "C-1", "name": "Ana"}
    steps = {(r.node_id, r.status) for r in journal.rows.values()}
    assert ("review", "ok") in steps and ("lookup", "ok") in steps
    # Each step names its node type, which Activity lists tool calls by.
    assert {r.node_id: r.node_type for r in journal.rows.values()}["lookup"] == "ops.action.tool"


async def test_a_small_amount_takes_the_false_port() -> None:
    tools, journal, saver = FakeTools(), MemoryJournal(), InMemorySaver()
    g = build(tools, journal, saver)
    await g.ainvoke({"input": {"customerId": "C-1", "amount": 5}}, config("r2"), durability="sync")
    values = (await g.aget_state(config("r2"))).values
    assert values[channel("small")]["out"]["outcome"] == "small" and tools.calls == []


@pytest.mark.parametrize(("lookup", "calls"), [(True, 1), (False, 2)])
async def test_a_crash_after_the_tool_step_returns_its_recorded_output(lookup: bool, calls: int) -> None:
    """The kill lands after the step row is finished and before LangGraph saves the step, so LangGraph runs the node
    again. With the recorded-output lookup the tool is called once; without it, twice (the non-vacuous case)."""
    tools, journal, saver = FakeTools(), MemoryJournal(), InMemorySaver()
    with pytest.raises(Killed):
        await build(tools, journal, saver, kill="lookup", lookup=lookup).ainvoke(
            {"input": PAYLOAD}, config("r3"), durability="sync"
        )
    g = build(tools, journal, saver, lookup=lookup)
    await g.ainvoke(None, config("r3"), durability="sync")
    assert len(tools.calls) == calls
    assert (await g.aget_state(config("r3"))).interrupts, "the run reached its review after the crash"


@pytest.mark.parametrize(
    ("recorded", "sent"),
    [(ToolResult(True, {"ref": "H-1"}), []), (None, ["r4:lookup:1:2"])],
)
async def test_a_dangling_write_is_reconciled_by_its_key_and_never_sent_again_under_it(
    recorded: ToolResult | None, sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Done at the gateway: its record is the result. No record: the gateway blocks the key, and the write is sent
    under the next attempt's key, never the first."""
    monkeypatch.setattr("ops_engine.compiler.sleep", _no_wait)
    tools, journal, saver = FakeTools(access="write", recorded=recorded), MemoryJournal(), InMemorySaver()
    with pytest.raises(Killed):
        # Killed after the if step: the checkpoint holds fields and big, the tool step has not run.
        await build(tools, journal, saver, kill="big").ainvoke({"input": PAYLOAD}, config("r4"), durability="sync")
    # The write's process died mid-call: its attempt row is left running.
    await journal.begin(StepRow("r4", "lookup", 1, 1, "running", "write", "r4:lookup:1:1", input={}))
    g = build(tools, journal, saver)
    await g.ainvoke(None, config("r4"), durability="sync")
    assert tools.calls == sent
    values = (await g.aget_state(config("r4"))).values
    assert values[channel("lookup")]["port"] == "ok"


async def test_a_read_is_retried_and_a_write_only_under_a_new_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ops_engine.compiler.sleep", _no_wait)
    reads, journal = FakeTools(fail=2), MemoryJournal()
    await build(reads, journal, InMemorySaver()).ainvoke({"input": PAYLOAD}, config("r5"), durability="sync")
    assert [r.status for r in await journal.steps("r5", "lookup", 1)] == ["error", "error", "ok"]
    # The write's call raised and the gateway has no record: sent again only under attempt 2's key.
    writes, journal = FakeTools(access="write", fail=1), MemoryJournal()
    g = build(writes, journal, InMemorySaver())
    await g.ainvoke({"input": PAYLOAD}, config("r6"), durability="sync")
    assert writes.calls == ["r6:lookup:1:1", "r6:lookup:1:2"]
    assert (await g.aget_state(config("r6"))).values[channel("lookup")]["port"] == "ok"


async def test_a_worker_killed_mid_write_finds_the_write_by_its_key_and_never_sends_it_again() -> None:
    tools, journal, saver = FakeTools(access="write", lost=Killed()), MemoryJournal(), InMemorySaver()
    with pytest.raises(Killed):
        await build(tools, journal, saver).ainvoke({"input": PAYLOAD}, config("r7"), durability="sync")
    assert [r.status for r in await journal.steps("r7", "lookup", 1)] == ["running"]
    g = build(tools, journal, saver)
    await g.ainvoke(None, config("r7"), durability="sync")
    assert tools.calls == ["r7:lookup:1:1"], "sent once"
    assert (await g.aget_state(config("r7"))).values[channel("lookup")]["port"] == "ok"


async def test_a_write_whose_call_raises_is_reconciled_not_failed() -> None:
    tools, journal = FakeTools(access="write", lost=TimeoutError()), MemoryJournal()
    g = build(tools, journal, InMemorySaver())
    await g.ainvoke({"input": PAYLOAD}, config("r8"), durability="sync")
    assert tools.calls == ["r8:lookup:1:1"]
    assert (await g.aget_state(config("r8"))).values[channel("lookup")]["port"] == "ok"


async def test_a_write_still_running_at_the_gateway_is_neither_done_nor_sent_again() -> None:
    tools = FakeTools(access="write", recorded=ToolResult(False, pending=True))
    journal, saver = MemoryJournal(), InMemorySaver()
    with pytest.raises(Killed):
        await build(tools, journal, saver, kill="big").ainvoke({"input": PAYLOAD}, config("r9"), durability="sync")
    await journal.begin(StepRow("r9", "lookup", 1, 1, "running", "write", "r9:lookup:1:1", input={}))
    with pytest.raises(WriteInDoubtError):
        await build(tools, journal, saver).ainvoke(None, config("r9"), durability="sync")
    assert tools.calls == []
    assert [r.status for r in await journal.steps("r9", "lookup", 1)] == ["running"]


class RefusingTools(FakeTools):
    """The system refuses the write's input: an answer, so the error port, never a retry."""

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        self.calls.append(key)
        return ToolResult(False, {"error": {"code": "INVALID_ARGUMENTS", "status": 400}})


async def test_an_error_port_is_recorded_as_an_error_and_returned_on_a_rerun() -> None:
    tools, journal, saver = RefusingTools(access="write"), MemoryJournal(), InMemorySaver()
    with pytest.raises(Killed):
        await build(tools, journal, saver, kill="lookup").ainvoke({"input": PAYLOAD}, config("r10"), durability="sync")
    (row,) = await journal.steps("r10", "lookup", 1)
    assert (row.status, row.port) == ("error", "error")
    await build(tools, journal, saver).ainvoke(None, config("r10"), durability="sync")
    assert len(tools.calls) == 1


def test_an_approved_write_reading_a_later_node_is_refused() -> None:
    raw: dict[str, Any] = BASIC.wire()
    for n in raw["nodes"]:
        if n["id"] == "review":
            n["parameters"]["approves"] = "lookup"  # lookup runs before the review: it does not follow it
        if n["id"] == "lookup":
            n["parameters"]["approvedBy"] = "review"
    checks = {(c["node"], c["code"]) for c in validate(parse(raw), default_registry())}
    assert ("review", "approval_order") in checks and ("lookup", "approval_order") in checks


async def test_a_review_will_not_approve_a_write_with_an_empty_input() -> None:
    raw: dict[str, Any] = {
        "schemaVersion": 2,
        "id": "w",
        "nodes": [
            {"id": "start", "type": "ops.trigger.request", "typeVersion": 1},
            {"id": "review", "type": "ops.flow.humanReview", "typeVersion": 1, "parameters": {"approves": "hold"}},
            {
                "id": "hold",
                "type": "ops.action.tool",
                "typeVersion": 1,
                "parameters": {
                    "operation": "place_hold",
                    "input": {"amount": "$.input.amount"},
                    "approvedBy": "review",
                },
            },
            *({"id": e, "type": "ops.flow.end", "typeVersion": 1} for e in ("ok", "no", "bad", "err")),
        ],
        "connections": [
            {"from": {"node": a, "port": p}, "to": {"node": b, "port": "in"}}
            for a, p, b in [
                ("start", "payload", "review"),
                ("review", "approve", "hold"),
                ("review", "reject", "no"),
                ("hold", "ok", "ok"),
                ("hold", "refused", "bad"),
                ("hold", "error", "err"),
            ]
        ],
    }
    d = parse(raw)
    assert validate(d, default_registry()) == []
    g = compile_definition(
        d,
        default_registry(),
        ports=EnginePorts(tools=FakeTools(access="write"), reviews=FakeReviews()),
        journal=MemoryJournal(),
        checkpointer=InMemorySaver(),
    )
    with pytest.raises(NodeFailedError, match="review could not open: hold has no amount to use") as failed:
        await g.ainvoke({"input": {}}, config("r11"), durability="sync")
    assert "amount is empty" in failed.value.detail, "the technical text stays behind the plain message"


class FakeAgents:
    def __init__(self, answer: AgentResult) -> None:
        self.answer = answer
        self.requests: list[AgentRequest] = []

    async def turn(self, request: AgentRequest) -> AgentResult:
        self.requests.append(request)
        return self.answer


AGENT_FLOW: dict[str, Any] = {
    "schemaVersion": 2,
    "id": "summary",
    "nodes": [
        {"id": "start", "type": "ops.trigger.request", "typeVersion": 1},
        {
            "id": "summarise",
            "type": "ops.ai.agent",
            "typeVersion": 1,
            "parameters": {
                "agent": "ag_advisor",
                "prompt": "Summarise the customer.",
                "input": {"customerId": "$.input.customerId"},
                "outputSchema": {"type": "object", "required": ["customerId", "summary"]},
            },
        },
        {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "summarised"}},
        {"id": "failed", "type": "ops.flow.end", "typeVersion": 1, "parameters": {"outcome": "failed"}},
    ],
    "connections": [
        {"from": {"node": "start", "port": "payload"}, "to": {"node": "summarise", "port": "in"}},
        {"from": {"node": "summarise", "port": "ok"}, "to": {"node": "done", "port": "in"}},
        {"from": {"node": "summarise", "port": "error"}, "to": {"node": "failed", "port": "in"}},
    ],
}


@pytest.mark.parametrize(
    ("answer", "port"),
    [
        (AgentResult(True, {"customerId": "CUS-1", "summary": "A retail customer."}), "ok"),
        (AgentResult(False, error="the answer did not match the schema", code="schema_error"), "error"),
        # customer_summary on shared, 2026-10-18: a port answered ok with no output, and the step took ok with null.
        (AgentResult(True, None), "error"),
    ],
)
async def test_an_agent_step_runs_a_turn_by_schema_and_a_mismatch_takes_the_error_port(
    answer: AgentResult, port: str
) -> None:
    d = parse(AGENT_FLOW)
    assert validate(d, default_registry()) == []
    agents = FakeAgents(answer)
    ports = EnginePorts(tools=FakeTools(), reviews=FakeReviews(), agents=agents)
    g = compile_definition(d, default_registry(), ports=ports, journal=MemoryJournal(), checkpointer=InMemorySaver())
    await g.ainvoke({"input": {"customerId": "CUS-1"}}, config("r12"), durability="sync")
    env = (await g.aget_state(config("r12"))).values[channel("summarise")]
    assert env["port"] == port
    (req,) = agents.requests
    assert req.turn_id == "r12:summarise:1" and req.output_schema is not None and '"CUS-1"' in req.message
    if port == "ok":
        assert env["out"] == {"customerId": "CUS-1", "summary": "A retail customer."}


async def test_a_dangling_write_is_reconciled_even_if_its_operation_is_now_a_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The row's own effects decide: an operation reclassified to read after a crash is reconciled as the write it was,
    so it is never sent again under its first key."""
    monkeypatch.setattr("ops_engine.compiler.sleep", _no_wait)
    tools, journal, saver = FakeTools(access="read", recorded=None), MemoryJournal(), InMemorySaver()
    with pytest.raises(Killed):
        await build(tools, journal, saver, kill="big").ainvoke({"input": PAYLOAD}, config("r13"), durability="sync")
    await journal.begin(StepRow("r13", "lookup", 1, 1, "running", "write", "r13:lookup:1:1", input={}))
    g = build(tools, journal, saver)
    await g.ainvoke(None, config("r13"), durability="sync")
    assert tools.calls == ["r13:lookup:1:2"], "never under its first key; once under the next, after no record"


def test_a_parameter_error_names_its_field() -> None:
    raw: dict[str, Any] = BASIC.wire()
    for n in raw["nodes"]:
        if n["id"] == "lookup":
            del n["parameters"]["operation"]  # required at the top: the missing property is the field
            n["parameters"]["input"] = "not an object"  # wrong type under a path: the first segment is the field
    found = {(c["code"], c["field"]) for c in validate(parse(raw), default_registry()) if c["node"] == "lookup"}
    assert ("invalid_parameter", "operation") in found and ("invalid_parameter", "input") in found
    others = [c for c in validate(parse(raw), default_registry()) if c["code"] != "invalid_parameter"]
    assert all(c["field"] is None for c in others)


async def test_an_agent_steps_own_model_and_tool_cap_reach_its_turn() -> None:
    # A step on an agent shared with chat needs its own model and a bound on its tool calls (customer_summary on shared,
    # 2026-10-18: the chat alias's low effort looped on tools); without them reaching the turn, neither applies.
    raw = json.loads(json.dumps(AGENT_FLOW))
    step = next(n for n in raw["nodes"] if n["id"] == "summarise")
    step["parameters"] |= {"model": "gpt-5.5-low", "maxToolCalls": 2}
    d = parse(raw)
    assert validate(d, default_registry()) == []
    agents = FakeAgents(AgentResult(True, {"customerId": "CUS-1", "summary": "A retail customer."}))
    ports = EnginePorts(tools=FakeTools(), reviews=FakeReviews(), agents=agents)
    g = compile_definition(d, default_registry(), ports=ports, journal=MemoryJournal(), checkpointer=InMemorySaver())
    await g.ainvoke({"input": {"customerId": "CUS-1"}}, config("r13"), durability="sync")
    (req,) = agents.requests
    assert (req.model_alias, req.max_tool_calls) == ("gpt-5.5-low", 2)


class PlanFirst:
    """An agent whose plans are reviewed: the first turn stops at its plan; a turn that carries the plan answers."""

    PLAN: ClassVar[dict[str, Any]] = {"title": "Check", "steps": [{"title": "Read", "status": "todo"}]}

    def __init__(self, then: AgentResult | Exception) -> None:
        self.then = then
        self.requests: list[AgentRequest] = []

    async def turn(self, request: AgentRequest) -> AgentResult:
        self.requests.append(request)
        if request.carried_plan is None:
            return AgentResult(False, error="plan waits", code="plan_review", plan=self.PLAN)
        if isinstance(self.then, Exception):
            raise self.then
        return self.then


@pytest.mark.parametrize("decision", ["approved", "rejected"])
async def test_an_agent_step_waits_for_its_plan_to_be_approved_and_is_not_run_again_before_it(decision: str) -> None:
    # A plan waiting for a person was raised as a failed attempt: retried three times, then the error port, with the
    # plan shown to nobody and the model paid each time.
    agents = PlanFirst(AgentResult(True, {"customerId": "CUS-1", "summary": "A retail customer."}))
    ports = EnginePorts(tools=FakeTools(), reviews=FakeReviews(), agents=agents)
    journal = MemoryJournal()
    g = compile_definition(
        parse(AGENT_FLOW), default_registry(), ports=ports, journal=journal, checkpointer=InMemorySaver()
    )
    await g.ainvoke({"input": {"customerId": "CUS-1"}}, config("r20"), durability="sync")
    (paused,) = (await g.aget_state(config("r20"))).interrupts
    assert paused.value["review_id"] == "r20:summarise:1" and paused.value["plan"] == PlanFirst.PLAN, paused.value
    assert len(agents.requests) == 1, "the turn ran again before anyone decided"
    # The worker resumes a plan review with the plan the run waited on (worker.py).
    resume = {"decision": decision, "by": "m", "reason": "Not this customer", "plan": paused.value["plan"]}
    await g.ainvoke(Command(resume=resume), config("r20"), durability="sync")
    env = (await g.aget_state(config("r20"))).values[channel("summarise")]
    if decision == "approved":
        assert env["port"] == "ok" and env["out"]["summary"] == "A retail customer.", env
        assert [r.carried_plan for r in agents.requests] == [None, PlanFirst.PLAN]
    else:
        assert (env["port"], env["out"]["code"], env["out"]["error"]) == ("error", "plan_rejected", "Not this customer")
        assert len(agents.requests) == 1, "a rejected plan ran the turn again"


async def test_an_outage_after_an_approved_plan_ends_the_step_as_a_recorded_failure() -> None:
    agents = PlanFirst(RuntimeError("the model is down"))
    ports = EnginePorts(tools=FakeTools(), reviews=FakeReviews(), agents=agents)
    journal = MemoryJournal()
    g = compile_definition(
        parse(AGENT_FLOW), default_registry(), ports=ports, journal=journal, checkpointer=InMemorySaver()
    )
    await g.ainvoke({"input": {"customerId": "CUS-1"}}, config("r21"), durability="sync")
    with pytest.raises(NodeFailedError):
        resume = {"decision": "approved", "by": "m", "plan": PlanFirst.PLAN}
        await g.ainvoke(Command(resume=resume), config("r21"), durability="sync")
    assert {r.status for r in journal.rows.values() if r.node_id == "summarise"} == {"error"}


class PlanThenWrite:
    """An agent whose plan is reviewed and whose write is held: a turn without the plan stops at it, one with the plan
    but without the write's approval stops at the write, and one with both answers."""

    CALL: ClassVar[dict[str, Any]] = {"tool": "freeze_account", "input": {"accountId": "CHQ-1"}, "step": "k1"}

    def __init__(self) -> None:
        self.requests: list[AgentRequest] = []

    async def turn(self, request: AgentRequest) -> AgentResult:
        self.requests.append(request)
        if request.carried_plan is None:
            return AgentResult(False, error="plan waits", code="plan_review", plan=PlanFirst.PLAN)
        if not request.approved_calls:
            return AgentResult(False, text="Freezing.", error="needs review", code="write_review", call=self.CALL)
        return AgentResult(True, {"customerId": "CUS-1", "summary": "Frozen."})


@pytest.mark.parametrize("decision", ["approved", "rejected"])
async def test_an_agent_steps_held_write_is_its_own_review_after_the_plan_and_runs_the_turn_with_both(
    decision: str,
) -> None:
    agents = PlanThenWrite()
    ports = EnginePorts(tools=FakeTools(), reviews=FakeReviews(), agents=agents)
    g = compile_definition(
        parse(AGENT_FLOW), default_registry(), ports=ports, journal=MemoryJournal(), checkpointer=InMemorySaver()
    )
    await g.ainvoke({"input": {"customerId": "CUS-1"}}, config("r22"), durability="sync")
    (plan,) = (await g.aget_state(config("r22"))).interrupts
    resume = {"decision": "approved", "by": "m", "plan": plan.value["plan"]}
    await g.ainvoke(Command(resume=resume), config("r22"), durability="sync")
    (held,) = (await g.aget_state(config("r22"))).interrupts
    assert (held.value["step_id"], held.value["pause"], held.value["call"]) == (
        "r22:summarise:1:1",
        1,
        PlanThenWrite.CALL,
    ), held.value
    approval = {"step": "k1", "inputHash": "h", "approvers": ["m"]}
    decided = {"decision": decision, "by": "m", "reason": "Under review", "call": PlanThenWrite.CALL}
    await g.ainvoke(Command(resume=decided | {"approval": approval}), config("r22"), durability="sync")
    env = (await g.aget_state(config("r22"))).values[channel("summarise")]
    if decision == "approved":
        assert env["port"] == "ok" and env["out"]["summary"] == "Frozen.", env
        last = agents.requests[-1]
        assert (last.carried_plan, last.approved_calls) == (
            PlanFirst.PLAN,
            ({"call": PlanThenWrite.CALL, "approval": approval},),
        )
        # The pass after each decision runs no turn for the pause already decided.
        assert len(agents.requests) == 3, [(r.carried_plan, r.approved_calls) for r in agents.requests]
    else:
        assert (env["port"], env["out"]["code"], env["out"]["error"]) == ("error", "write_rejected", "Under review")
        assert len(agents.requests) == 2, "a rejected write ran the turn again"
