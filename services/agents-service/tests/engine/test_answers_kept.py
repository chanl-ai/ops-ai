"""An answer to a waiting run is kept as its giver was told, by failure mode: an answer taken after the time limit fell
due is dropped for the timeout; a slow request wipes the wait of the step the run has reached since; and of two
different answers at one moment both are confirmed, or the one the run does not go on with takes the other's approval
away. On PostgreSQL and SQL Server with the real worker and the app's routes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from ops_agents.api.auth import Principal
from ops_engine.definition import WorkflowDefinition
from tests.engine.answer_flows import (
    ANSWERS,
    DAY_H,
    Served,
    after_each_commit,
    decided,
    due_now,
    end,
    graph,
    run_of,
    waits_at,
)
from tests.engine.approved_writes import WRITE, ApprovedWrites
from tests.engine.review_flows import paused
from tests.engine.test_worker import M, drain

REVIEW, WAIT_FOR = "ops.flow.humanReview", "ops.flow.waitFor"

# The step each way of answering finishes, and the port it then leaves by.
STEPS: dict[str, tuple[tuple[str, dict[str, Any]], str]] = {
    "decision": ((REVIEW, {"title": "Check it", "slaHours": DAY_H, "onTimeout": "expire"}), "approve"),
    "link": ((WAIT_FOR, {"timeoutSeconds": DAY_H * 3600}), "ok"),
}


@pytest.mark.parametrize("how", ["decision", "link"])
async def test_an_answer_given_after_the_limit_fell_due_holds_as_its_giver_was_told(served: Served, how: str) -> None:
    step, port = STEPS[how]
    limited = graph(
        "answered_late",
        {"first": step, "answered": end("answered"), "expired": end("expired")},
        ("start", "payload", "first"),
        ("first", port, "answered"),
        ("first", "timeout", "expired"),
    )
    tenant, run_id, _, w = await paused(served.engine, limited)
    await due_now(served.engine, tenant, run_id, "timeout")
    accepted = await ANSWERS[how](served, tenant, run_id)
    await drain(w)
    run = await run_of(served.engine, tenant, run_id)
    assert (accepted, run["status"], run["outcome"]) == (
        accepted, "succeeded", "answered" if accepted else "expired",
    ), run  # fmt: skip


@pytest.mark.parametrize("how", ["decision", "link"])
async def test_a_slow_request_leaves_the_wait_of_the_step_the_run_has_reached_since(
    served: Served, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    step, port = STEPS[how]
    two = graph(
        "two_waits",
        {"first": step, "second": (REVIEW, {"title": "Check it again"}), "done": end("done")},
        ("start", "payload", "first"),
        ("first", port, "second"),
        ("second", "approve", "done"),
    )
    tenant, run_id, _, w = await paused(served.engine, two)
    passes: list[int] = []

    async def a_worker_takes_what_is_queued() -> None:
        passes.append(await drain(w))

    with after_each_commit(monkeypatch, a_worker_takes_what_is_queued):
        assert await ANSWERS[how](served, tenant, run_id)
    await a_worker_takes_what_is_queued()
    assert sum(passes) == 1, f"the answer was not worked once: {passes}"
    run = await run_of(served.engine, tenant, run_id)
    assert waits_at(run) == ("waiting", "second"), run
    assert await decided(served, tenant, run_id)
    await drain(w)
    run = await run_of(served.engine, tenant, run_id)
    assert (run["status"], run["outcome"]) == ("succeeded", "done"), run


CORRECTED = graph(
    "corrected",
    {
        "review": (REVIEW, {"title": "Check the read", "editable": "$.input"}),
        "done": end("done", output="$.nodes.review.out.edited.name"),
    },
    ("start", "payload", "review"),
    ("review", "approve", "done"),
)
NOTE = {
    "name": "approve",
    "call": {"node": "note"},
    "inputs": [{"name": "text", "type": "string", "label": "Note"}],
}
COMPLETED = graph(
    "completed",
    {
        "review": (REVIEW, {"title": "Write the note", "options": [NOTE, {"name": "reject"}]}),
        "note": (
            "ops.action.tool",
            {
                "operation": WRITE,
                "input": {"customerId": "C-1", "text": "$.input.name"},
                "approvedBy": "review",
            },
        ),
        "done": end("done", output="$.nodes.note.out.text"),
    },
    ("start", "payload", "review"),
    ("review", "approve", "note"),
    ("note", "ok", "done"),
)
N = replace(M, name="n@x", email="n@x")


def a_corrected_name(text: str) -> dict[str, Any]:
    return {"edited": {"name": text}}


def another_text(text: str) -> dict[str, Any]:
    return {"text": text}


@pytest.mark.parametrize(
    ("flow", "other", "said"),
    [
        pytest.param(CORRECTED, N, a_corrected_name, id="two_people_correct_a_value"),
        pytest.param(COMPLETED, M, another_text, id="one_person_approves_two_inputs"),
    ],
)
async def test_of_two_different_answers_at_one_moment_the_run_goes_on_with_the_one_confirmed(
    served: Served,
    monkeypatch: pytest.MonkeyPatch,
    flow: WorkflowDefinition,
    other: Principal,
    said: Callable[[str], dict[str, Any]],
) -> None:
    tenant, run_id, _, w = await paused(served.engine, flow)
    w.host.ports.tools = ApprovedWrites(served, tenant)
    told: dict[str, bool] = {}

    async def the_other_answers_in_full() -> None:
        if "Ann" not in told:
            told["Ann"] = False
            told["Ann"] = await decided(served, tenant, run_id, inputs=said("Ann"))

    with after_each_commit(monkeypatch, the_other_answers_in_full):
        told["Bea"] = await decided(served, tenant, run_id, by=other, inputs=said("Bea"))
    await drain(w)
    run = await run_of(served.engine, tenant, run_id)
    confirmed = [name for name, taken in told.items() if taken]
    # A write left without its approval is refused, and the run ends with no output.
    assert (confirmed, run["status"]) == ([run["output"]], "succeeded"), (told, run)
