"""The loop kinds and the run trace on the wire: one source for the service, the SDKs and the console
(docs/design/agents-v2/automatic-mode-and-loop-kinds.md, "Interfaces"; api.md, the trace route)."""

from __future__ import annotations

from typing import Literal

from pydantic import JsonValue

from .chat import ModeName, ModeStep, ReplyUsage, ServiceShape

__all__ = ["LoopKindOut", "ModeName", "ModeStep", "RunTrace", "StepUsage", "TraceStep"]
Requirement = Literal["agents", "sandbox", "workflow", "rubric"]
StepKind = Literal["model", "tool", "mode", "plan", "agent_asked", "handoff", "interrupt", "guardrail"]


class LoopKindOut(ServiceShape):
    """One loop kind an agent can run, with its own settings as JSON Schema; the console draws the form from it."""

    kind: str
    name: str
    description: str
    when_to_use: str
    settings_schema: dict[str, JsonValue]
    requires: list[Requirement]
    # False when the install lacks what the kind requires, or the kind arrives in a later release.
    available: bool
    unavailable_reason: str | None = None


class StepUsage(ServiceShape):
    """One model step's calls and tokens, from its turn's record. Cost is the run's (RunTrace.usage), from the model
    gateway's call log, so no step carries a second cost."""

    calls: int
    input_tokens: int
    output_tokens: int


class TraceStep(ServiceShape):
    index: int
    kind: StepKind
    title: str
    started_at: str
    duration_ms: int | None = None
    status: str | None = None
    model: str | None = None
    tool: str | None = None
    call_id: str | None = None
    detail: dict[str, JsonValue] | None = None
    usage: StepUsage | None = None
    # A tool step's input and output as stored, masked when the agent masks personal data.
    input: JsonValue = None
    output: JsonValue = None
    # The call was answered from an earlier result of the same call, not run again.
    replayed: bool = False


class RunTrace(ServiceShape):
    """One run's steps, read back from the thread's event log: what ran, in order, and the modes it used."""

    run_id: str
    thread_id: str
    agent_id: str | None = None
    loop: str | None = None
    agent_version: int | None = None
    modes: list[ModeStep]
    steps: list[TraceStep]
    stop_reason: str | None = None
    # What the run spent, the same figures its reply carries (ChatMessage.usage); absent with no call recorded.
    usage: ReplyUsage | None = None
    # The conversation's budget the run ran under, in USD; absent when none was set.
    budget_usd: float | None = None
