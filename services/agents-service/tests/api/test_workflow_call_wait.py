"""How long a workflow call waits for its run, by failure mode: a call nobody is in (a workflow's agent step, a
schedule) gets the short wait of a chat turn, so it goes on without a result no card shows and no next message reads;
a chat turn waits as long as an unattended call and leaves its reply no time to answer."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from ops_agent_kernel.ports import ToolOutcome
from ops_agents.api import child_runs
from ops_agents.api.auth import Principal
from ops_agents.api.child_runs import ChildRuns, acting_for
from ops_agents.api.deps import Runtime
from ops_agents.api.engine_runs import start_run
from ops_agents.store.tenancy import LOCAL_TENANT, tenant_scope
from ops_engine.store import RunRow, RunStore
from tests.api.test_engine_workflow_tool import (
    publish,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.api.test_workflow_call_next_message import ENDS, worked
from tests.engine.test_wait_and_reminders import flow

Stack = tuple[AsyncClient, Runtime]


def person() -> Principal:
    """Someone who may run the team's workflows, as the person of a chat turn."""
    return Principal(
        name="jane",
        email="jane@harborpine.example",
        team_id="local",
        tenant_id=LOCAL_TENANT,
        team_ids=("local",),
        role="builder",
        roles={"local": "builder"},
    )


def wait_seconds() -> float:
    # Not on child_runs yet: read through Any so the missing function fails the test, not the type check.
    module: Any = child_runs
    return float(module.wait_seconds())


def test_a_call_nobody_is_in_waits_three_times_as_long_as_a_chat_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 7.0)
    assert wait_seconds() == 21.0, "nobody is in the turn: no card shows the run and no next message reads it"
    with acting_for(person()):
        assert wait_seconds() == 7.0, "a chat turn's person reads the run from the card"
    # The many tests that set the wait to nothing get no wait, whoever the turn is for.
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", 0.0)
    assert wait_seconds() == 0.0


# The short wait, the pause between two reads of the run, and the read at which a worker ends the run: the eleven
# reads before it take at least 0.55 seconds, past the short wait and well inside the long one (1.5 seconds).
SHORT_WAIT, POLL, ENDS_AT_READ = 0.5, 0.05, 12


async def call_whose_run_ends_after_the_short_wait(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> ToolOutcome:
    """Calls a one-step workflow as a tool; a worker ends its run at the call's twelfth read of it. Counted in reads,
    not in time, so a call that waits the short wait never meets the worker however slow the machine is. Real time
    because the wait is the behaviour under test: at most the short wait for a person, about 0.6 seconds for nobody."""
    report = flow(
        "report", {"id": "made", "type": "ops.flow.end", "typeVersion": 1, "parameters": ENDS["finishes"]}, {}
    )
    await publish(rt, report)
    read = RunStore.row
    reads: list[int] = []

    async def start_then_count(*args: Any, **kwargs: Any) -> Any:
        made = await start_run(*args, **kwargs)
        reads.append(0)
        return made

    async def read_and_count(self: RunStore, run_id: str) -> RunRow | None:
        if reads and reads[0] >= 0:
            reads[0] += 1
            if reads[0] == ENDS_AT_READ:
                reads[0] = -1  # the worker's own reads are not the call's
                await worked(rt)
        return await read(self, run_id)

    monkeypatch.setattr(child_runs, "start_run", start_then_count)
    monkeypatch.setattr(RunStore, "row", read_and_count)
    monkeypatch.setattr(child_runs, "ENGINE_WAIT_SECONDS", SHORT_WAIT)
    monkeypatch.setattr(child_runs, "ENGINE_POLL_SECONDS", POLL)
    with tenant_scope(LOCAL_TENANT):
        return await ChildRuns(rt).run(
            workflow=report.id, arguments={}, key="turn_1:call_1", parent_thread_id="th_none", parent_run_id=None
        )


async def test_a_call_nobody_is_in_gets_the_result_of_a_run_that_ends_after_the_short_wait(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    outcome = await call_whose_run_ends_after_the_short_wait(rt, monkeypatch)
    assert outcome.ok is True and outcome.output["status"] == "finished", outcome.output


async def test_a_chat_turn_does_not_wait_for_a_run_that_ends_after_the_short_wait(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rt = stack
    with acting_for(person()):
        outcome = await call_whose_run_ends_after_the_short_wait(rt, monkeypatch)
    # The call worked and its run goes on: the reply answers with the run's card.
    assert outcome.ok is True and outcome.output["status"] == "queued", outcome.output
    assert outcome.not_ended, outcome
