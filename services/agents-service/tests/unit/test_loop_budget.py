"""The loop budget: the kernel's own tools capped together at three a turn, and the last step kept for the answer.

One test per way it breaks: a tool-happy model ends the turn with no answer (F7); search_tools spends every step;
present past the built-in cap breaks the turn instead of answering (F8); a gated write on the step before the last is
lost (F9)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.events import TurnFinished
from ops_agent_kernel.kernel import BUILTIN_LIMIT, run_turn
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import Answer, Reply, ToolCall, tool_names
from ops_agent_kernel.types import (
    AgentSettings,
    LoopSettings,
    Passage,
    PromptFragment,
    ToolGrant,
    TurnRequest,
    TurnResult,
)
from ops_service_kit.http import Json
from tests.conftest import model_on

CASES = ToolGrant(
    "find_cases", "ops", "Find cases", "read", {"type": "object", "properties": {"search": {"type": "string"}}}
)
HOLD = ToolGrant(
    "place_wire_hold",
    "Payments Hub",
    "Hold a wire",
    "write",
    {"type": "object", "properties": {"id": {"type": "string"}}},
)
ANSWER = "Three cases are open."


def settings(steps: int = 4) -> AgentSettings:
    return AgentSettings(
        "ag_ops", 1, [PromptFragment("You are Ops Assistant.")], "test-model", 10, steps, max_builtin_calls=3
    )


class Tools:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        self.calls.append(tool)
        return ToolOutcome(True, {"cards": [], "summary": f"{len(self.calls)} case(s)"})


class NoKnowledge:
    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
        return []


def told_to_answer(messages: list[Json]) -> bool:
    """The last tool result is the built-in cap's instruction to answer in text."""
    back = [str(m.get("content") or "") for m in messages if m.get("role") == "tool"]
    return bool(back) and "answer in text" in back[-1]


def calls_made(messages: list[Json]) -> int:
    return sum(len(cast(list[Json], m.get("tool_calls") or [])) for m in messages if m.get("role") == "assistant")


def eager(pick: Callable[[Any, Any], tuple[str, dict[str, Any]] | None]) -> ModelEndpoint:
    """A model that calls whatever `pick(offered names, messages)` returns while it is offered, else answers, and
    answers once told to; one that ignores the instruction is the step-limit case (tests/api/test_turn_limits.py)."""

    def script(messages: list[Json], tools: list[Json]) -> Answer:
        call = None if told_to_answer(messages) else pick(sorted(tool_names(tools)), messages)
        if call is None:
            return ANSWER
        name, args = call
        return Reply(tool_calls=[ToolCall(name, args)])

    return model_on(script)


async def run(req: TurnRequest, model: ModelEndpoint, tools: Tools) -> TurnResult:
    events = [e async for e in run_turn(req, KernelPorts(model=model, tools=tools, knowledge=NoKnowledge()))]
    last = events[-1]
    assert isinstance(last, TurnFinished)
    return last.result


async def test_a_tool_happy_model_answers_on_the_last_step() -> None:
    # F7: a model that reads while any read is offered spent all its steps and ended on the step-limit notice.
    tools = Tools()
    # A new search each step: the same call twice is answered from the first and closes the tools on its own.
    model = eager(lambda offered, m: ("find_cases", {"search": f"s{len(m)}"}) if "find_cases" in offered else None)
    result = await run(TurnRequest("t1", "th1", settings(3), [CASES], user_turn="Everything open"), model, tools)
    assert result.stop_reason == "final", result
    assert result.text == ANSWER
    assert len(tools.calls) == 2


async def test_search_tools_stops_after_three_calls_and_the_turn_answers() -> None:
    # The step budget went on free search_tools calls (eight in one turn) and the reply was the step-limit notice.
    tools = Tools()
    model = eager(lambda offered, _m: ("search_tools", {"query": "apps"}) if "search_tools" in offered else None)
    result = await run(TurnRequest("t1", "th1", settings(8), [CASES], user_turn="Which apps?"), model, tools)
    searches = [c for c in result.tool_calls if c.tool == "search_tools"]
    assert result.text == ANSWER and result.stop_reason == "final", result
    assert [c.status for c in searches] == ["ok", "ok", "ok", "error"]
    assert searches[-1].output == {"error": BUILTIN_LIMIT.format(cap=3)}


async def test_present_past_the_builtin_cap_answers_in_text() -> None:
    # F8: present after the cap is refused with an instruction and the turn still completes with an answer.
    def pick(offered: list[str], messages: list[Json]) -> tuple[str, dict[str, Any]] | None:
        made = calls_made(messages)
        if made < 3 and "search_tools" in offered:
            return "search_tools", {"query": "cases"}
        if "present" in offered:
            return "present", {"shape": "rows", "data": [{"case": "C-1"}]}
        return None

    tools = Tools()
    result = await run(TurnRequest("t1", "th1", settings(8), [CASES], user_turn="Cases"), eager(pick), tools)
    shown = [c for c in result.tool_calls if c.tool == "present"]
    assert result.text == ANSWER and result.status == "completed", result
    assert [c.status for c in shown] == ["error"] and shown[0].view is None


async def test_a_write_on_the_step_before_the_last_still_pauses_for_approval() -> None:
    # F9: closing tools at the last step must not lose a gated write asked for on the step before it.
    tools = Tools()
    model = eager(lambda offered, _m: ("place_wire_hold", {"id": "W-1"}) if "place_wire_hold" in offered else None)
    # A single-step agent: the write is the one call of the step before the last, with no plan step ahead of it.
    req = TurnRequest("t1", "th1", settings(2), [HOLD], user_turn="Hold W-1", loop=LoopSettings("single"))
    result = await run(req, model, tools)
    assert result.status == "interrupted" and result.interrupt is not None, result
    assert tools.calls == []
