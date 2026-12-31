"""GET /v1/models/calls?threadId=, the sums per run, by failure mode: a run's sum holds another tenant's or another
thread's calls, a call the request's filters leave out, or only the rows of the page asked for; a row is not
the usage shape agents-service reads."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from ops_contracts.chat import StepUsage
from ops_models.store.calls import CallLogRow

from .conftest import Models
from .test_call_list import _list, _row, _seed  # pyright: ignore[reportPrivateUsage]


def _call(n: int, tenant: str, thread: str, run: str | None, *, cached: int = 0, outcome: str = "ok") -> CallLogRow:
    row = _row(n, f"workflow:by-run-{tenant}", tenant, outcome=outcome)
    return {**row, "thread_id": thread, "run_id": run, "cached_input_tokens": cached}


def _by_run(listed: dict[str, Any]) -> dict[str | None, dict[str, Any]]:
    runs: list[dict[str, Any]] = listed.get("byRun") or []
    return {r["runId"]: {k: v for k, v in r.items() if k != "runId"} for r in runs}


def _spent(calls: int, read: int, cached: int, written: int, cost: str) -> dict[str, Any]:
    """A row beside its run id: the usage shape agents-service reads (`StepUsage`), every field sent, null included."""
    spent = StepUsage(calls=calls, input_tokens=read, output_tokens=written, cached_input_tokens=cached, cost=cost)
    return {"usage": spent.model_dump(by_alias=True)}


async def test_a_threads_runs_are_summed_from_its_own_matching_calls_on_every_page(models: Models) -> None:
    mark = uuid4().hex[:8]
    mine, other = f"t_run_mine_{mark}", f"t_run_other_{mark}"
    thread, beside = f"th_{mark}", f"th_beside_{mark}"
    await _seed(
        models,
        mine,
        [
            _call(0, mine, thread, "run_a", cached=4),
            _call(1, mine, thread, "run_a", cached=6),
            _call(2, mine, thread, "run_a", outcome="denied"),
            _call(3, mine, thread, "run_b"),
            _call(4, mine, thread, None),
            _call(5, mine, beside, "run_a"),
            # One provider attempt of a call that was retried: part of its call, never a call of its own.
            {**_call(7, mine, thread, "run_a", cached=50, outcome="retried"), "attempt_of": "mc_first_attempt"},
        ],
    )
    await _seed(models, other, [_call(6, other, thread, "run_a", cached=9)])

    # One row a page: the sums count every matching call, as the key totals do.
    got = await _list(models, mine, threadId=thread, outcome="ok", pageSize=1)
    assert got["pagination"]["total"] == 4, got["pagination"]
    assert _by_run(got) == {
        "run_a": _spent(2, 21, 10, 41, "0.037500"),
        "run_b": _spent(1, 13, 0, 23, "0.050000"),
        None: _spent(1, 14, 0, 24, "0.062500"),
    }
    theirs = await _list(models, other, threadId=thread, outcome="ok")
    assert _by_run(theirs) == {"run_a": _spent(1, 16, 9, 26, "0.087500")}
    # Every outcome: the sums count the calls the page counts, a retried attempt left out of both.
    every = await _list(models, mine, threadId=thread)
    assert (every["pagination"]["total"], sum(r["usage"]["calls"] for r in every["byRun"])) == (5, 5), every["byRun"]
    # No thread named, or an empty one: runs are not summed over a tenant's whole log, and the member says so
    # with null.
    for unnamed in ({}, {"threadId": ""}):
        whole = await _list(models, mine, **unnamed)
        assert "byRun" in whole and whole["byRun"] is None, (unnamed, whole.get("byRun", "no byRun member"))
