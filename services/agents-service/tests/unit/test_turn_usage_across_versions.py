"""A `turn` event is saved by one version of the service and read by another while instances restart one after another:
the usage it saves holds only the fields every version's usage model takes, and the cached count is read back from
either place it has been saved in."""

from __future__ import annotations

from ops_agent_kernel.types import TokenUsage, TurnResult
from ops_agents.api.run_trace import trace_of
from ops_agents.graphs.common import turn_event
from ops_agents.store.events import EventOut
from ops_contracts.wire import ServiceShape


# The fields of `StepUsage` in packages/contracts/src/ops_contracts/chat.py at 183e7f10d.
class UsageWithoutTheCachedCount(ServiceShape):
    """The usage model of the version that has no cached count: it refuses a field it does not name."""

    calls: int
    input_tokens: int
    output_tokens: int
    cost: str | None = None
    seconds: float | None = None
    model: str | None = None


def _read(data: object) -> int | None:
    event = EventOut(id="e1", seq=1, type="turn", thread_id="th_1", run_id="run_1", node="agent", at="t", data=data)
    [step] = trace_of("th_1", "run_1", [event]).steps
    assert step.usage is not None
    return step.usage.cached_input_tokens


def test_a_turns_saved_usage_is_read_by_a_version_without_the_cached_count_and_the_trace_still_shows_it() -> None:
    spent = TokenUsage(input_tokens=30, output_tokens=1, requests=1, cached_input_tokens=20)
    turn = TurnResult(turn_id="t1", status="completed", stop_reason="final", text="", tool_calls=[], citations=[])
    turn.usage = spent
    saved = turn_event(turn, loop="react", version=1)
    read = UsageWithoutTheCachedCount.model_validate(saved["usage"])
    assert (read.calls, read.input_tokens, read.output_tokens) == (1, 30, 1)
    inside = {k: v for k, v in saved.items() if k != "cachedInputTokens"}
    inside["usage"] = {"calls": 1, "inputTokens": 30, "outputTokens": 1, "cachedInputTokens": 20}
    assert (_read(saved), _read(inside)) == (20, 20)
    turn.usage = TokenUsage(input_tokens=30, output_tokens=1, requests=1)
    assert _read(turn_event(turn, loop="react", version=1)) is None
