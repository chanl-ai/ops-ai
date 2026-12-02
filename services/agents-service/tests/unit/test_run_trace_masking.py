"""A trace step's tool input and output are masked by the server when the agent's privacy setting says so
(k-console.html, test 9): the trace is read by people other than the one who asked."""

from __future__ import annotations

from ops_agents.api.run_trace import trace_of
from ops_agents.store.events import EventOut

CALL = {
    "id": "call_1",
    "tool": "lookup_customer",
    "status": "ok",
    "durationMs": 12,
    "input": {"email": "rosa.diaz@example.com"},
    "output": {"note": "Reach her at rosa.diaz@example.com"},
    "cached": True,
}


def _event() -> EventOut:
    return EventOut(id="e1", seq=1, type="tool_call", thread_id="th_1", run_id="run_1", node="agent", at="t", data=CALL)


def test_a_tool_steps_input_and_output_are_masked_when_the_agent_masks_personal_data() -> None:
    [step] = trace_of("th_1", "run_1", [_event()], mask=True).steps
    assert "rosa.diaz@example.com" not in f"{step.input}{step.output}", (step.input, step.output)
    assert step.replayed is True, "a call answered from an earlier result reads as replayed"
    [plain] = trace_of("th_1", "run_1", [_event()], mask=False).steps
    assert plain.output == CALL["output"] and plain.input == CALL["input"]
