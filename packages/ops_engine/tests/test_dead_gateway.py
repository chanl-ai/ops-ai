"""A write whose gateway claimed it and died, by failure mode: an unsafe write is sent again; an idempotent one is
never sent again and holds the run; a checkable one is sent again though a read shows it ran. And a write whose
gateway is alive and still running it at the step's limit is taken for dead: sent twice, or left for a person."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from ops_engine import default_registry
from ops_engine.compiler import WriteNeedsPersonError, channel, compile_definition
from ops_engine.definition import parse
from ops_engine.journal import MemoryJournal, StepRow
from ops_engine.ports import EnginePorts, ToolResult, WriteClass

from .test_compiler import BASIC, PAYLOAD, FakeReviews, FakeTools, Killed, build, config

LOST = ToolResult(False, {"callId": "gwc_1", "error": None}, reason="the gateway lost the call", lost=True)


class ClassedTools(FakeTools):
    """A write tool of one class whose gateway lost its first call; a checkable one's read finds it done."""

    def __init__(self, kind: WriteClass | None) -> None:
        super().__init__(access="write", recorded=LOST)
        self.kind: WriteClass | None = kind

    async def write_class(self, operation: str) -> WriteClass:
        return "unsafe" if self.kind is None else self.kind

    async def read_back(self, operation: str, input: dict[str, Any]) -> ToolResult | None:
        return ToolResult(True, {"id": input.get("customer_id"), "seen": True})


@pytest.mark.parametrize("kind", [None, "unsafe", "idempotent", "checkable"])
async def test_a_write_after_a_dead_gateway_goes_by_its_class(kind: WriteClass | None) -> None:
    run = f"dg-{kind}"
    tools, journal, saver = ClassedTools(kind), MemoryJournal(), InMemorySaver()
    with pytest.raises(Killed):
        await build(tools, journal, saver, kill="big").ainvoke({"input": PAYLOAD}, config(run), durability="sync")
    await journal.begin(StepRow(run, "lookup", 1, 1, "running", "write", f"{run}:lookup:1:1", input={}))
    graph = build(tools, journal, saver)
    if kind in (None, "unsafe"):
        with pytest.raises(WriteNeedsPersonError):
            await graph.ainvoke(None, config(run), durability="sync")
        assert tools.calls == [], "an unsafe write was sent again after its gateway died"
        return
    await graph.ainvoke(None, config(run), durability="sync")
    lookup = (await graph.aget_state(config(run))).values[channel("lookup")]
    assert lookup["port"] == "ok", lookup
    sent = [f"{run}:lookup:1:2"] if kind == "idempotent" else []
    assert tools.calls == sent, "an idempotent write is sent once more, a checkable one settled by its read"


class SlowTools(FakeTools):
    """A write tool of one class whose gateway is still running the call when the step's limit passes, and finishes
    it afterwards. Until then a read of the system finds nothing."""

    def __init__(self, kind: WriteClass) -> None:
        super().__init__(access="write")
        self.kind: WriteClass = kind
        self.finished = False

    async def call(
        self, operation: str, input: dict[str, Any], key: str, generation: int | None, token: str | None
    ) -> ToolResult:
        self.calls.append(key)
        return await asyncio.Future[ToolResult]()  # no answer inside the limit

    async def find(self, key: str, operation: str) -> ToolResult | None:
        return ToolResult(True, {"ref": "H-1"}) if self.finished else ToolResult(False, pending=True)

    async def write_class(self, operation: str) -> WriteClass:
        return self.kind

    async def read_back(self, operation: str, input: dict[str, Any]) -> ToolResult | None:
        return None


async def _no_wait(seconds: float) -> None:
    """Stands in for the wait between attempts."""


@pytest.mark.parametrize("kind", ["idempotent", "checkable", "unsafe"])
async def test_a_write_still_running_at_its_steps_limit_is_sent_once_and_the_next_pass_takes_its_result(
    kind: WriteClass, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ops_engine.compiler.sleep", _no_wait)
    run, wire = f"slow-{kind}", BASIC.wire()
    next(n for n in wire["nodes"] if n["id"] == "lookup")["parameters"]["timeoutSeconds"] = 0.2
    tools, journal, saver = SlowTools(kind), MemoryJournal(), InMemorySaver()
    ports = EnginePorts(tools=tools, reviews=FakeReviews())
    graph = compile_definition(parse(wire), default_registry(), ports=ports, journal=journal, checkpointer=saver)
    stopped = "nothing"
    try:
        await graph.ainvoke({"input": PAYLOAD}, config(run), durability="sync")
    except Exception as e:
        stopped = type(e).__name__
    # The gateway is alive and has the call: the pass stops to look again later, with no second send and no person.
    assert (stopped, tools.calls) == ("WriteInDoubtError", [f"{run}:lookup:1:1"]), (stopped, tools.calls)

    tools.finished = True
    await graph.ainvoke(None, config(run), durability="sync")
    lookup = (await graph.aget_state(config(run))).values[channel("lookup")]
    assert (lookup["port"], lookup["out"], len(tools.calls)) == ("ok", {"ref": "H-1"}, 1), (lookup, tools.calls)
