"""A workflow called from chat whose run has not ended when the call answers, by failure mode: the next message reads
the run as still going when it may have ended, or loses the line that says not to start it again; a run that waits on a
run it started is told as waiting for something outside."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import pytest
from httpx import AsyncClient

from ops_agent_kernel.ports import ToolOutcome
from ops_agents.api import child_runs
from ops_agents.api.chat_history import history_entry
from ops_agents.api.child_runs import ChildRuns
from ops_agents.api.deps import Runtime
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_contracts.chat import ChatMessage, ToolCall
from ops_contracts.skill_run import called_as
from ops_service_kit.http import Json
from tests.api.test_engine_workflow_tool import (
    call_with_a_worker,
    publish,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.engine.test_start_workflow import REVIEWED_CASE, intake
from tests.engine.test_wait_and_reminders import REVIEW, flow, wait

Stack = tuple[AsyncClient, Runtime]


@dataclass
class Started:
    """A real workflow and how to call it as a chat's tool does."""

    workflow: str
    start: Callable[[str], Awaitable[ToolOutcome]]

    @property
    def tool(self) -> str:
        return called_as("workflow", self.workflow)


async def not_ended(run: str, stack: Stack, monkeypatch: pytest.MonkeyPatch) -> Started:  # noqa: F811
    _, rt = stack
    if run == "still going":
        report = flow("slow_report", wait(seconds=600), {"out": "done"})
        await publish(rt, report)
        monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)

        async def unworked(key: str) -> ToolOutcome:
            with tenant_scope(LOCAL_TENANT):
                return await ChildRuns(rt).run(
                    workflow=report.id, arguments={}, key=key, parent_thread_id="th_none", parent_run_id=None
                )

        return Started(report.id, unworked)
    review = flow("checked_report", REVIEW, {"approve": "ok", "reject": "no"})
    return Started(review.id, lambda key: call_with_a_worker(rt, monkeypatch, review, key=key))


@pytest.mark.parametrize("run", ["still going", "waits for a review"])
async def test_the_next_message_reads_where_the_run_was_and_not_to_start_it_again(
    run: str,
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = await not_ended(run, stack, monkeypatch)
    outcome = await called.start("turn_1:call_1")

    def line(given: Json) -> str:
        """The call as the next turn's prompt holds it, from the reply that stored it."""
        call = ToolCall(
            id="c1",
            name=called.tool,
            server="workflows",
            input=given,
            output=outcome.output,
            status="success",
            duration_ms=1,
        )
        reply = ChatMessage(id="m2", role="assistant", content="Not ready yet.", at="t", tool_calls=[call])
        reads = history_entry(reply)["reads"]
        assert isinstance(reads, list) and len(reads) == 1, reads
        return str(reads[0])

    said = line({"customer": "Priya Natarajan"})
    assert not re.search(r"\bis still going|\bIt goes on|\bIt waits", said), said
    assert "when this call returned" in said and "may have ended since" in said, said
    assert said.index("Do not start it again") < said.index("when this call returned"), said
    # A long input takes most of the line, which is cut at its end.
    long: Json = {"customer": "x" * (500 - len(json.dumps({"customer": ""})))}
    assert "Do not start it again" in line(long), line(long)


async def test_a_run_that_waits_on_a_run_it_started_says_so(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    await publish(rt, REVIEWED_CASE)
    # Its own steps end at once; the run it started waits for a person.
    outcome = await call_with_a_worker(rt, monkeypatch, intake({"workflow": "case"}), key="turn_1:call_1")
    assert outcome.ok is True and outcome.output["status"] == "waiting", outcome.output
    assert outcome.output["waitingFor"] == "runs" and "reviewId" not in outcome.output, outcome.output
    told = str(outcome.for_model)
    assert "runs it started" in told and "outside" not in told, told
