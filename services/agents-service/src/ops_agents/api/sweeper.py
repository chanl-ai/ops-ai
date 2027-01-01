"""The sweeper: finds threads whose lease expired (their process died mid-run), records the dead run as crashed,
takes the lease, and continues the thread from its last checkpoint on this process. A chat reply is a queued turn
that a workflow worker takes over instead (chat_turns.py); this loop keeps the runs that are not turns: approval
resumes, POST /v1/threads/{id}/runs/stream and the threads of agents and workflows a chat called. Each sweep also
serves the agents a start could not read (agent_registry.serve_unread).

LangGraph continues from a checkpoint when invoked with no input: tasks that finished before the crash keep their
saved writes, and the task that was running when the process died runs again from its start. A run that died before
its first checkpoint has nothing to continue, so it is restarted with the input the journal kept.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any, cast

from langgraph.types import Command

from ops_engine.store import RUN_PREFIX, TURN, WorkQueue, reconciler
from ops_service_kit.http import Json
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import an_object
from ops_store import background, isolation
from ops_store.background import HeartbeatStore

from ..store.background import BackgroundJobs
from ..store.engine import EngineTransactions
from ..store.leases import LeaseHeldError
from ..store.reviews import ReviewStore
from ..store.tenancy import RUN_RECONCILER
from .agent_input import sent_to_agent, turn_input
from .agent_registry import serve_unread
from .deps import Runtime
from .email_trigger import POLL_LEASE_PREFIX
from .run_person import requester_in_record
from .runs import config, execute, graph_store, pending, require_graphs, resolve
from .tenant_tasks import as_thread_tenant
from .turn_stop import request_stop, stop_of

log = get_logger("ops_agents.api.sweeper")


async def recover(
    rt: Runtime, thread_id: str, dead_run_id: str, *, dead_owner: str | None = None, dead_generation: int | None = None
) -> str | None:
    """Continues one thread whose lease expired. Returns the recovery run id, or None when another sweeper won."""
    store, leases = graph_store(rt), rt.leases
    assert leases is not None
    run_id = new_id("run")
    try:
        generation = await leases.acquire(thread_id, run_id)
    except LeaseHeldError:
        return None  # Another process's sweeper, or a new run, took it first.
    row, graph = await resolve(rt, thread_id)
    snapshot = await graph.aget_state(config(thread_id))
    # The takeover recorded the dead run as crashed (Leases.on_dead_run); this adds which nodes were running, and
    # records it where no hook is set.
    await store.mark_crashed(
        dead_run_id,
        now_iso(),
        owner=dead_owner,
        running=list(snapshot.next),
        generation=dead_generation,
        by_generation=generation,
    )
    # A stop the person asked for after the reply died names the dead run: it holds for the run that continues it.
    if (asked := stop_of(await store.meta(thread_id), dead_run_id)) is not None:
        await request_stop(store, thread_id, run_id, str(asked.get("by") or ""))
    from .hitl_facade import carry_on, nested_thread  # noqa: PLC0415 - the reviews' module; only a recovery needs it

    waiting = pending(snapshot)
    if asked is None and waiting and nested_thread(waiting[0]) is not None:
        # The turn waits on its helper agent, so it has no step of its own to run again: it goes on as decided.
        await store.set_thread_status(thread_id, "interrupted", now_iso(), generation=generation)
        await leases.release(thread_id, run_id)
        return await carry_on(rt, thread_id)
    graph_input: Any = None
    if waiting and nested_thread(waiting[0]) is not None:
        # Stopped once its helper's decision was copied here: the run reads the decision and ends by the stop, since a
        # decided card has nothing left to press.
        kept = (await ReviewStore(store.engine).decisions_of(thread_id)).get(str(waiting[0]["id"]))
        graph_input = Command(resume=kept.review["resume"]) if kept is not None else None
    if not snapshot.created_at:
        dead = await store.run(dead_run_id)
        journal = an_object((dead.input if dead else None) or {}, "the dead run's input")
        graph_input = Command(resume=journal["resume"]) if "resume" in journal else journal.get("input")
        # A run the route started goes on with the caller's fields, for the person its thread records.
        if isinstance(graph_input, dict) and dead is not None and dead.kind == "input" and sent_to_agent(row):
            stored = cast(Json, graph_input)
            graph_input = turn_input(
                str(row["graph"]), stored, person=requester_in_record(row), sent_at=stored.get("sent_at")
            )
    if not await store.start_run(
        run_id, thread_id, "recovery", now_iso(), {"recovers": dead_run_id}, generation=generation
    ):
        await leases.release(thread_id, run_id)
        return None
    log.info("recovery_started", thread=thread_id, crashed_run=dead_run_id, run=run_id, owner=leases.owner)
    async for _ in execute(rt, row, graph, graph_input=graph_input, run_id=run_id, kind="recovery"):
        pass
    # A turn a person stopped has ended. A stopped helper has too, and the turn that asked it goes on with that.
    if asked is None or cast(Json, row["meta"]).get("calledBy"):
        await carry_on(rt, thread_id)
    log.info("recovery_finished", thread=thread_id, run=run_id)
    return run_id


async def sweep_once(rt: Runtime, jobs: BackgroundJobs | None = None) -> list[str]:
    require_graphs(rt)
    assert rt.leases is not None
    await serve_unread(rt)
    recovered: list[str] = []
    turns = WorkQueue(EngineTransactions(rt.db), rt.leases.owner, rt.leases.ttl)
    for lease in await rt.leases.expired():
        if lease.thread_id.startswith(RUN_PREFIX):
            continue  # A workflow runner thread: its worker reclaims it through the lapsed work claim, never this loop.
        if lease.thread_id.startswith(POLL_LEASE_PREFIX):
            continue  # A mailbox poll's lease: the next poll takes it over once it has expired.
        if await turns.open_of(lease.thread_id, TURN):
            continue  # A chat reply's: a workflow worker takes its turn over (chat_turns.py), never this loop.
        try:
            if run := await as_thread_tenant(
                rt,
                lease.thread_id,
                lambda lease=lease: logged(
                    jobs,
                    recover(
                        rt, lease.thread_id, lease.run_id, dead_owner=lease.owner, dead_generation=lease.generation
                    ),
                ),
            ):
                recovered.append(run)
        except Exception as e:  # One bad thread must not stop the sweep of the others.
            log.exception("recovery_failed", thread=lease.thread_id, error=type(e).__name__)
    return recovered


async def logged(jobs: BackgroundJobs | None, recovering: Awaitable[str | None]) -> str | None:
    """Recovers inside the thread's team and logs the job there, so the team sees it in Activity."""
    run = await recovering
    if run and jobs is not None:
        await jobs.record("sweeper", "Picked up a run whose worker stopped, and ran it to its end", "done")
    return run


async def sweep_forever(rt: Runtime, interval: float, *, beats: HeartbeatStore, jobs: BackgroundJobs) -> None:
    """The sweeper, a listed background process: a failed sweep is retried and shows in its heartbeat. The first sweep
    waits one interval, as before: at start-up it would run beside the seeds, and on one SQLite connection (the API
    tests) its transaction takes the seed's first insert."""
    assert rt.leases is not None
    leases = rt.leases

    async def once() -> int:
        return len(await sweep_once(rt, jobs))

    async def waiting() -> int:
        return sum(1 for x in await leases.expired() if not x.thread_id.startswith((RUN_PREFIX, POLL_LEASE_PREFIX)))

    await background.run(
        "sweeper", once, stop=asyncio.Event(), store=beats, every_s=interval, waiting=waiting, first_in=interval
    )


async def reconcile_runs(tx: EngineTransactions) -> list[str]:
    """One pass of the run reconciler (ops_engine/store/reconciler.py): finds every tenant's workflow runs with
    nothing behind them and gives each its state inside its own tenant. Returns the run ids it changed; one run that
    fails to settle is logged and the rest go on."""
    changed: list[str] = []
    for finding in await reconciler.find(tx):
        try:
            with isolation.tenant_wide(RUN_RECONCILER, tenant_id=finding.tenant_id):
                if await reconciler.settle(tx, finding):
                    changed.append(finding.run_id)
                    log.warning("engine_run_stuck", run=finding.run_id, action=finding.action, reason=finding.reason)
        except Exception as e:
            log.exception("engine_run_reconcile_failed", run=finding.run_id, error=type(e).__name__)
    return changed


async def reconcile_forever(
    tx: EngineTransactions, stop: asyncio.Event, *, beats: HeartbeatStore, every_s: float = 60.0
) -> None:
    """The run reconciler as a listed background process (Background page), every minute in the workflow worker."""

    async def once() -> int:
        return len(await reconcile_runs(tx))

    await background.run("run_reconciler", once, stop=stop, store=beats, every_s=every_s, first_in=every_s)
