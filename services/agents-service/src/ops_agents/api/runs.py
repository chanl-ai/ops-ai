"""Running a graph on a thread, shared by the streaming route and the sweeper: one code path for the lease
heartbeat, the journal and the event shape `{event, runId, seq, node?, data?}`."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import AbstractContextManager, aclosing, suppress
from typing import Any, cast

from langgraph.types import Command

from ops_agents.graphs.agent_wrapper import new_turn
from ops_agents.graphs.definition import ROUTE_NODE, WorkflowDefinition
from ops_checkpointer import LeaseSupersededError
from ops_service_kit.errors import ApiError, Conflict, NotFound
from ops_service_kit.http import Json
from ops_service_kit.ids import now_iso
from ops_service_kit.logging import get_logger
from ops_store import isolation
from ops_store.isolation import Isolation
from ops_store.retry import refusal

from ..store.events import EventLog
from ..store.graphs import TOOLS_ALLOWED, GraphStore, StoredThread, ThreadRow
from ..store.leases import Heartbeat, Leases
from ..store.reviews import ReviewStore
from .agent_input import as_recorded, is_agent_graph, sent_to_agent
from .deps import Runtime
from .event_log import designed_type
from .option_inputs import held_steps
from .run_kind import kind_of
from .run_person import running_for

log = get_logger("ops_agents.api.runs")

# Fan-out across attachments runs at most this many tasks at once (LangGraph's own concurrency limit).
MAX_CONCURRENCY = 4
RECURSION_LIMIT = 60


class GraphsUnavailable(ApiError):
    status = 503
    code = "model_unavailable"


class LeaseLostError(RuntimeError):
    pass


def graph_store(rt: Runtime) -> GraphStore:
    """The threads, runs and versions as stored rows. Reading them needs no model, so a list or a queue loads with
    none configured; running or resuming a graph asks `require_graphs` first."""
    if rt.graph_store is None:
        raise GraphsUnavailable(rt.model_error or "Graphs are not available: no model is configured.")
    return rt.graph_store


def require_graphs(rt: Runtime) -> Leases:
    """The leases a run holds, when the graph runtime is up; 503 model_unavailable when no model is configured, so a
    route that runs or resumes a graph refuses before it starts."""
    if not rt.graphs or rt.leases is None:
        raise GraphsUnavailable(rt.model_error or "Graphs are not available: no model is configured.")
    return rt.leases


def config(thread_id: str, generation: int | None = None, run_id: str | None = None, kind: str | None = None) -> Json:
    """`generation` is the run's lease generation; every checkpoint and gateway write of the run carries it (E2b).
    `run_id` lets each usage row name the run that spent it (E12). `kind`: whether its calls are made as test or as
    live (run_kind.kind_of), under the key a workflow run's mode has."""
    configurable: Json = {"thread_id": thread_id}
    if generation is not None:
        configurable["lease_generation"] = generation
    if run_id is not None:
        configurable["run_id"] = run_id
    if kind is not None:
        configurable["engine_mode"] = kind
    return {
        "configurable": configurable,
        "max_concurrency": MAX_CONCURRENCY,
        "recursion_limit": RECURSION_LIMIT,
    }


def pending(snapshot: Any) -> list[Json]:
    """Each interrupt the thread waits on as `{id, payload}`. The payload is the checkpointed value as stored, which
    need not be an object (or JSON); a reader narrows it."""
    return [{"id": i.id, "payload": i.value} for i in getattr(snapshot, "interrupts", ())]


async def definition(rt: Runtime, name: str, version: int) -> WorkflowDefinition:
    stored = await graph_store(rt).version(name, version)
    if stored is None:
        raise NotFound(f"{name} version {version}")
    return WorkflowDefinition.model_validate(stored.definition)


async def resolve(rt: Runtime, thread_id: str) -> tuple[dict[str, Any], Any]:
    """The thread and the graph it runs on: a code graph by name, or its pinned workflow version compiled from JSON."""
    row = await graph_store(rt).thread_row(thread_id)
    if row is None:
        # Another tenant's or team's thread is not found either: the store and the database never return it.
        raise NotFound("Thread")
    stored = row.model_dump()
    # Strict: a thread whose meta is not an object, or whose overrides are neither an object nor null, does not resolve.
    found = (await resolve_rows(rt, [ThreadRow.model_validate(stored)])).graphs[thread_id]
    if isinstance(found, ApiError):
        raise found
    return stored, found


# A thread's graph, compiled from code or from its pinned workflow version; LangGraph ships no type stubs, so the
# runtime holds compiled graphs untyped (Runtime.graphs).
Graph = Any


class Resolved:
    """Threads' graphs by thread id, each a graph or the error `resolve` raises for it, and the workflow versions read
    on the way, by (name, version)."""

    def __init__(
        self, graphs: dict[str, Graph | ApiError], versions: dict[tuple[str, int], WorkflowDefinition]
    ) -> None:
        self.graphs = graphs
        self.versions = versions


async def resolve_rows(rt: Runtime, rows: Sequence[ThreadRow]) -> Resolved:
    """`resolve` for threads already read, with every pinned workflow version they name read in one statement, so a
    list resolves its rows in a fixed number of reads."""
    try:
        require_graphs(rt)
    except GraphsUnavailable as e:
        return Resolved({r.id: e for r in rows}, {})
    pinned = {(r.graph, r.version) for r in rows if r.graph not in rt.graphs and r.version}
    stored = await graph_store(rt).versions_at(pinned)
    versions = {k: WorkflowDefinition.model_validate(v.definition) for k, v in stored.items()}
    graphs: dict[str, Graph | ApiError] = {}
    for r in rows:
        tid, name = r.id, r.graph
        if name in rt.graphs:
            graphs[tid] = rt.graphs[name]
            continue
        d = versions.get((name, r.version)) if r.version else None
        if d is None:
            graphs[tid] = NotFound(f"{name} version {r.version}")
        elif d.digest() != r.digest:
            graphs[tid] = Conflict(
                f"Stored {name} version {r.version} no longer matches the thread's digest.", code="digest_mismatch"
            )
        else:
            assert rt.workflows is not None
            graphs[tid] = rt.workflows.get(d)
    return Resolved(graphs, versions)


def as_thread_team(row: Json) -> AbstractContextManager[Isolation]:
    """The thread's team, for a write to its state outside a run (a parent's state after its child ends). Every
    checkpoint is in exactly one team, its thread's, whoever the caller is."""
    return isolation.scope(isolation.tenant(), str(row["team_id"]))


class _Failed:
    def __init__(self, error: BaseException) -> None:
        self.error = error


_DONE = object()


async def _in_thread_team(row: Json, events: AsyncGenerator[Json]) -> AsyncGenerator[Json]:
    """`events`, produced in a task that acts as the thread's team, so the run's checkpoints are in that team whether
    a person of the team, the dev caller (every team of the tenant) or a resume started it. A scope held across this
    generator's yields would be reset in whatever context closes it; the task keeps it to the run (as
    tenant_tasks.py does for the sweeper)."""
    queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=1)
    scope = as_thread_team(row)

    async def produce() -> None:
        with scope:
            try:
                async with aclosing(events):
                    async for e in events:
                        await queue.put(e)
            except asyncio.CancelledError:
                raise
            except BaseException as error:  # carried to the consumer, which raises it where the stream is read
                await queue.put(_Failed(error))
                return
        await queue.put(_DONE)

    task = asyncio.create_task(produce())
    try:
        while (item := await queue.get()) is not _DONE:
            if isinstance(item, _Failed):
                raise item.error
            yield item
    finally:
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def with_allowed(row: Json, graph_input: Any) -> Any:
    """`graph_input` with the writes the thread's row keeps as allowed, for a turn of an agent's graph."""
    tools = cast(Json, row.get("meta") or {}).get(TOOLS_ALLOWED)
    if not tools or not is_agent_graph(str(row["graph"])):
        return graph_input
    if isinstance(graph_input, dict):
        return cast(Json, graph_input) | {"tools_allowed": tools}
    if isinstance(graph_input, Command):
        update = cast(Json, graph_input.update or {}) | {"tools_allowed": tools}
        return Command(resume=graph_input.resume, update=update)
    return graph_input


async def execute(
    rt: Runtime, row: Json, graph: Any, *, graph_input: Any, run_id: str, kind: str
) -> AsyncGenerator[Json]:
    """`_execute`, with each event written to the thread event log before it is yielded, so a client re-attaching
    mid-run, and a crash, see every event the stream has sent.

    On SQLite (tests and local runs) the events are written when the run ends instead: its engine shares one
    connection, and a write from this consumer would interleave with a node's own writes running in LangGraph's tasks
    and lose one of them."""
    engine = graph_store(rt).engine
    deferred: list[Json] | None = [] if engine.dialect.name == "sqlite" else None

    async def write(e: Json) -> None:
        type_ = designed_type(e)
        if type_ is None:
            return
        try:
            await EventLog(engine).append(
                thread_id=cast(str, row["id"]),
                team_id=cast(str, row["team_id"]),
                run_id=run_id,
                type_=type_,
                node=cast(str | None, e.get("node")),
                data=e.get("data"),
            )
        except Exception as exc:  # A lost log write must not stop the run; the journal still records the event.
            log.exception("event_log_append_failed", thread=row["id"], run=run_id, error=type(exc).__name__)

    finished = False
    try:
        run = _execute(rt, row, graph, graph_input=graph_input, run_id=run_id, kind=kind)
        # Every path that runs a chat thread (a turn, a recovery, a resume) acts for the thread's person.
        with running_for(row):
            async for e in _in_thread_team(row, run):
                if deferred is None:
                    await write(e)
                else:
                    deferred.append(e)
                if e["event"] == "end":
                    finished = cast(Json, e.get("data") or {}).get("status") == "done"
                yield e
    finally:
        for e in deferred or []:
            await write(e)
    if finished and cast(Json, row.get("meta") or {}).get("startedBy") in ("agent", "workflow"):
        from .child_runs import tell_parent  # noqa: PLC0415 - child_runs imports this module

        await tell_parent(rt, row)


async def _execute(
    rt: Runtime, row: Json, graph: Any, *, graph_input: Any, run_id: str, kind: str
) -> AsyncGenerator[Json]:
    """Runs the graph on the thread while holding its lease (already taken by the caller), and releases it at the end.
    If another owner takes the lease over mid-run, the run stops and the lease is left to its new owner."""
    store, leases = graph_store(rt), rt.leases
    assert leases is not None
    thread_id = cast(str, row["id"])
    if isinstance(graph_input, dict):
        if is_agent_graph(str(row["graph"])):
            graph_input = new_turn(cast(Json, graph_input))
    elif sent_to_agent(row):
        answer = graph_input.resume if isinstance(graph_input, Command) else None
        graph_input = Command(resume=answer, update=as_recorded(row))
    graph_input = with_allowed(row, graph_input)
    events: list[Json] = []
    status = "error"
    heartbeat = Heartbeat(leases, thread_id, run_id)
    heartbeat.start()
    generation = await leases.generation_of(thread_id, run_id)
    environment = await kind_of(store, StoredThread.model_validate(row))

    def event(name: str, node: str | None = None, data: Any = None) -> Json:
        e: Json = {"event": name, "runId": run_id, "seq": len(events)}
        if node is not None:
            e["node"] = node
        if data is not None:
            e["data"] = data
        events.append(e)
        return e

    try:
        yield event(
            "run_start", data={"graph": row["graph"], "kind": kind, "owner": leases.owner, "generation": generation}
        )
        if generation is not None and rt.saver is not None and hasattr(rt.saver, "araise_fence"):
            # Before the first read: from here on a stalled previous owner's checkpoint writes are refused.
            await rt.saver.araise_fence(thread_id, generation)
        # R9: a thread routed to people stops at the next step that ends with no write in flight.
        from .routing import WRITE_KINDS, mark_route_applied, plan_kinds, remaining, requested_route  # noqa: PLC0415

        plan = await plan_kinds(rt, row)
        route = await requested_route(rt, thread_id) if plan is not None else None

        async def stream(graph_input: Any, *, stop_for_route: bool) -> AsyncIterator[Json]:
            nonlocal route
            in_flight: set[str] = set()
            steps = graph.astream(
                graph_input,
                config(thread_id, generation, run_id, environment),
                stream_mode=["tasks", "custom", "updates"],
                # LangGraph's default ("async") saves a step's checkpoint while the next step already runs, so a
                # refused write from a superseded owner would not stop its next step (and that step's model and
                # tool calls). "sync" saves before the next step starts: a refusal stops the stale owner there.
                durability="sync",
            )
            # Closed explicitly: leaving early for a route cancels in-flight reads here, not whenever it is collected.
            async with aclosing(steps):
                async for mode, chunk in steps:
                    if heartbeat.lost.is_set():
                        raise LeaseLostError("Another process took over this thread's lease; this run stopped.")
                    if mode == "tasks":
                        if "result" in chunk:
                            in_flight.discard(chunk["name"])
                            # LangGraph reports a task that raised with a `result` key too, so the error is carried.
                            yield event(
                                "node_end",
                                chunk["name"],
                                {"interrupted": bool(chunk.get("interrupts")), "error": chunk.get("error") is not None},
                            )
                            writing = plan is not None and any(plan.get(n) in WRITE_KINDS for n in in_flight)
                            if stop_for_route and plan is not None and not writing:
                                route = await requested_route(rt, thread_id)
                                if route is not None:
                                    return
                        else:
                            in_flight.add(chunk["name"])
                            yield event("node_start", chunk["name"])
                    elif mode == "custom":
                        yield event(chunk["event"], chunk.get("node"), chunk.get("data"))
                    elif mode == "updates" and "__interrupt__" in chunk:
                        for i in chunk["__interrupt__"]:
                            yield event("interrupt", data={"id": i.id, "payload": i.value})

        if route is None:
            async for e in stream(graph_input, stop_for_route=True):
                yield e
        if route is not None and plan is not None:
            values = (await graph.aget_state(config(thread_id))).values
            skipped = remaining(plan, values)
            yield event("route.skipped", data={"reason": route.get("reason"), "by": route.get("by"), "nodes": skipped})
            await graph.aupdate_state(
                config(thread_id, generation), {"route_reason": route.get("reason")}, as_node=ROUTE_NODE
            )
            await mark_route_applied(rt, thread_id, run_id)
            async for e in stream(None, stop_for_route=False):
                yield e
        after = await graph.aget_state(config(thread_id))
        waiting = pending(after)
        status = "interrupted" if waiting else "done"
        if waiting and (steps := held_steps(cast(Json, waiting[0]["payload"]))):
            # Each round is approved on its own. A time limit asks again inside the same step, which writes no
            # checkpoint, so that round has no time of its own to start from.
            asked_at = None if kind == "timer" else after.created_at
            await ReviewStore(store.engine).start_over(thread_id, str(waiting[0]["id"]), steps, asked_at=asked_at)
        yield event("end", data={"status": status})
    except (LeaseLostError, LeaseSupersededError) as e:
        status = "lease_lost"
        yield event("error", data={"message": str(e)})
    except Exception as e:  # The run's error is the stream's last event; the checkpoint keeps the last good step.
        status = "error"
        if (passing := refusal(e)) is not None:
            # The message holds no SQL. The code offers the person Retry, so only a run with a question of its own has
            # it: that one goes on under its own keys.
            from .chat_threads import ASKED_KINDS  # noqa: PLC0415 - chat_threads imports this module

            log.warning("run_let_another_save_go_first", thread=thread_id, run=run_id, error=type(e).__name__)
            code: Json = {"errorCode": passing.code} if kind in ASKED_KINDS else {}
            yield event("error", data={"message": passing.message, **code})
        else:
            yield event("error", data={"message": f"{type(e).__name__}: {e}"})
    finally:
        await heartbeat.stop()
        await store.finish_run(run_id, status, events, now_iso(), generation=generation)
        if status != "lease_lost":
            try:
                await store.set_thread_status(
                    thread_id,
                    {"done": "idle", "interrupted": "interrupted"}.get(status, "error"),
                    now_iso(),
                    generation=generation,
                )
            except LeaseSupersededError:
                # Superseded at the very end: the new owner's journal and timers stand, and this run lets go.
                status = "lease_lost"
        if status != "lease_lost":
            # Before the lease goes, so a poller cannot resume the thread against timers not yet written.
            from .timers import sync_timers  # noqa: PLC0415 - timers.py imports this module

            try:
                await sync_timers(rt, thread_id, generation=generation)
            except Exception as e:  # The lease must still be released; a missed timer write is logged, not fatal.
                log.exception("timer_sync_failed", thread=thread_id, error=type(e).__name__)
            await leases.release(thread_id, run_id)
            # Replies that arrived on a channel while this run held the thread are delivered now, in order (E6).
            from .channels.inbox import drain  # noqa: PLC0415 - channels.inbox imports this module

            try:
                await drain(rt, thread_id)
            except Exception as e:  # The run is over either way; a missed delivery is retried by the next drain.
                log.exception("inbox_drain_failed", thread=thread_id, error=type(e).__name__)
