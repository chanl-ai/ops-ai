"""A run's trace, read back from the thread's event log: the steps the run took, in the order they were written, and
the modes its turns used (automatic-mode-and-loop-kinds.md, "Data model"). Nothing here is stored twice: a mode step
is the `mode` event the kernel's `ModeChanged` was emitted as, so the trace and the stream cannot disagree. The cost is
the reply's own (chat_threads.reply_usage), read from the same call log.
"""

from __future__ import annotations

from typing import Any, cast

from ops_contracts.loops import ModeStep, RunTrace, StepUsage, TraceStep
from ops_pii import masked
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import json_object

from ..store.events import EventOut


def _data(e: EventOut) -> Json:
    return json_object(e.data)


def _usage(d: Json) -> StepUsage | None:
    u = json_object(d.get("usage"))
    if not u:
        return None
    # The cached count is saved beside `usage` (graphs/common.turn_event); an event that holds it inside is read too.
    beside = d.get("cachedInputTokens")
    return StepUsage.model_validate(u if beside is None else {**u, "cachedInputTokens": beside})


def trace_of(
    thread_id: str, run_id: str, events: list[EventOut], *, agent_id: str | None = None, mask: bool = True
) -> RunTrace:
    """`mask` is the agent's privacy setting: a tool step's input and output are masked for every reader, as the
    stream masks them, when it is on."""
    steps: list[TraceStep] = []
    modes: list[ModeStep] = []
    stop: str | None = None
    loop: str | None = None
    version: int | None = None
    budget: float | None = None

    def add(kind: Any, title: str, e: EventOut, **fields: Any) -> None:
        steps.append(TraceStep(index=len(steps), kind=kind, title=title, started_at=e.at, **fields))

    def shown(value: object) -> JsonValue:
        return cast(JsonValue, masked(value) if mask else value)

    for e in events:
        d = _data(e)
        if e.type == "mode":
            step = ModeStep.model_validate(d)
            modes.append(step)
            add("mode", step.mode, e, detail={"reason": step.reason, "fixed": step.fixed})
        elif e.type == "plan":
            add(
                "plan",
                str(d.get("title") or "Plan"),
                e,
                detail={"steps": d.get("steps"), "revision": d.get("revision")},
            )
        elif e.type == "tool_call" and d.get("status") != "running":
            tool = str(d.get("tool") or "")
            add(
                "tool",
                tool,
                e,
                tool=tool,
                call_id=d.get("id"),
                status=d.get("status"),
                duration_ms=d.get("durationMs"),
                input=shown(d.get("input")),
                output=shown(d.get("output")),
                replayed=bool(d.get("cached")),
            )
        elif e.type in ("waiting", "waiting_review"):
            add("interrupt", "Waiting for a person", e, status="waiting")
        elif e.type == "run.settings":
            budget = cast(float | None, d.get("budgetUsd"))
        elif e.type == "turn":
            stop = str(d.get("stopReason") or "") or None
            loop = cast(str | None, d.get("loop")) or loop
            version = cast(int | None, d.get("agentVersion")) or version
            # A turn that reached its discovery cap may still answer (stop reason final); the step names the cap.
            capped = d.get("discoveryCapReached")
            add(
                "model",
                str(d.get("model") or "model"),
                e,
                model=d.get("model"),
                status=d.get("status"),
                usage=_usage(d),
                detail={"discoveryCapReached": capped} if capped is not None else None,
            )
    return RunTrace(
        run_id=run_id,
        thread_id=thread_id,
        agent_id=agent_id,
        loop=loop,
        agent_version=version,
        modes=modes,
        steps=steps,
        stop_reason=stop,
        budget_usd=budget,
    )
