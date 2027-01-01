"""The worker loop: claims work, takes the run's thread lease, runs the compiled graph and records how it ended.

One claimed row is one pass over a run: a start runs it from its trigger (or continues from its last checkpoint after
a crash), a resume answers the review it waits on. While it runs, a heartbeat renews both the thread lease and the
work claim. A worker that dies leaves both to lapse; the next claim takes the row over with a higher lease generation
and LangGraph continues from the last checkpoint, where the node wrapper returns every recorded step without running
it. A pass that fails is tried again only when its error's kind is retryable (ops_contracts.errors.CODES), after a
jittered wait no shorter than the error's retry-after; a non-retryable error fails the run at once, and a run whose
MAX_PASSES attempts are used pauses as Stuck with its last error, for Retry. A busy lease, a shutdown or a deploy
gives the claim back without using an attempt (workflow-runner.md section 4).

The sweeper is this claim: a lapsed claim is what a crashed run looks like here. The v1 sweeper in the API process
leaves engine threads (RUN_PREFIX) alone.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast

from langgraph.types import Command

from ops_checkpointer import LeaseSupersededError
from ops_contracts.errors import CODES, ModelUsed, RunError, code_of, run_error
from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger
from ops_store import background
from ops_store.retry import jittered, try_again

from .compiler import (
    CHANNEL,
    LINK,
    SENT,
    CompiledCache,
    NodeFailedError,
    WriteInDoubtError,
    WriteNeedsPersonError,
    WriteUncertainError,
    failure_code,
    shown,
    technical,
)
from .definition import Finisher, WorkflowDefinition, parse
from .journal import FAILING_PORTS, RunCancelledError
from .node_types import TypeRegistry
from .ports import EnginePorts, EventPort, LeaseBusyError, LeasePort
from .store import TERMINAL, DefinitionStore, RunRow, RunStore, SqlJournal, Transactions, Work, WorkQueue
from .store.clock import now_iso
from .store.runs import STARTS_OVER, WOKEN
from .store.work import TURN

__all__ = ["MAX_PASSES", "TURN", "Worker", "WorkerHost"]

log = get_logger("ops_engine.worker")

MAX_PASSES = 4
# The longest wait before a failed pass is tried again, by attempt: an outage such as a service restart is ridden
# out. Each wait is jittered over the whole span (ops_store.retry).
PASS_WAITS = (5.0, 30.0, 120.0)
# A write still in doubt after this many passes (backoff capped at 30 s, so about ten minutes) fails its run for a
# person to settle: the gateway expires a stale claim to lost well before, so this is reached only when it cannot.
RECURSION_LIMIT = 100

# A failure that no step reported: the engine itself, its database or a definition that no longer compiles.
UNEXPECTED = "The run stopped on an error outside its steps. The technical detail is in the run's events."


def failure_of(e: Exception) -> tuple[str, str, RunError]:
    """(plain message, technical detail, the error model's record) for a pass that failed. A step's failure keeps its
    code, step and attempt; an outside call that failed before a step ran (the tools service restarting) is that
    call's failure, and anything else is ours (`internal_error`)."""
    if isinstance(e, NodeFailedError):
        err = run_error(
            e.code,
            e.plain,
            step=e.step,
            step_name=e.step_name,
            attempt=e.attempt,
            of=e.of,
            retry_after_seconds=e.retry_after,
        )
        return e.plain, e.detail, err
    return UNEXPECTED, technical(e), run_error(failure_code(e), UNEXPECTED)


# The error model's code for a step that left by a way of failing and led the run to a failure End.
PORT_CODES = {
    "error": "ended_as_failure",
    "refused": "forbidden",
    "unreadable": "schema_mismatch",
    "timeout": "step_too_long",
}


class ClaimLostError(RuntimeError):
    pass


def pass_wait(attempts: int, retry_after: float | None) -> float:
    """The wait before a failed pass's next attempt: jittered over its PASS_WAITS span, and never shorter than the
    error's retry-after."""
    return jittered(PASS_WAITS[min(attempts, len(PASS_WAITS)) - 1], retry_after)


# The review deadline when the host gives none: the workspace setting's own default.
DEFAULT_REVIEW_HOURS = 8.0
# How long a time limit waits before it is looked at again while an answer to the same pause is queued.
ANSWER_FIRST_S = 5.0
# A time limit that fell due after an answer the run went Stuck with.
SetAside = Literal["stuck"]

# What a turn that ran out of time says: on its row, and through the host on the reply.
TURN_TOO_LONG = "The reply took too long, so it was stopped."


@dataclass
class WorkerHost:
    """What the host process (agents-service) hands the worker: its tenancy, ports and stores."""

    tx: Transactions
    registry: TypeRegistry
    ports: EnginePorts
    leases: LeasePort
    events: EventPort
    checkpointer: Any
    # Runs a claimed run's pass under the tenant its row names: the host's isolation context, entered with a named
    # reason, as its loops do for a claimed thread.
    run_scope: Callable[[str], AbstractContextManager[object]]
    owner: str
    concurrency: int = 4
    # Work rows one team (or concurrency key) may run at once across every worker, its chat replies counted apart from
    # its runs; None for no cap (work.py).
    team_cap: int | None = None
    # Called with the run before its pass, inside the pass's own task: the host records the run's team, so what the
    # pass sends on (a tool call's service token) names the team the run belongs to, as a person's request would.
    enter_run: Callable[[RunRow], None] | None = None
    # The tenant's review deadline in hours, for a review step that sets none (the workspace's reviewSlaHours).
    review_hours: Callable[[], Awaitable[float]] | None = None
    # Records a reminder on a review still waiting, with the run and {node, iteration, n, title, openedAt,
    # waitedHours}: the host reports it as its `task.reminder` service event. None records only the run's own event.
    remind: Callable[[RunRow, Json], Awaitable[None]] | None = None
    # Called with the run and a paused step's payload before the run is recorded as waiting. The third argument is
    # None for a step asked now, or when the step was asked, for one a later pass finds still open.
    review_opened: Callable[[RunRow, Json, str | None], Awaitable[None]] | None = None
    # Called with the run and the payload of an answer that came after its step's time limit, before its row is
    # taken back: the host takes back what it recorded with that answer.
    answer_refused: Callable[[RunRow, Json], Awaitable[None]] | None = None
    # The URL and token an outside system resumes a step parked on its work with, from the run and its waiting
    # state; None gives a parked step no callback, so only its event or its time limit wakes it.
    resume_link: Callable[[RunRow, Json, float], dict[str, str]] | None = None
    # Runs a chat turn this worker claimed (the process that queued it died): continues its thread and answers None,
    # or a delay in seconds to give the claim back after (its thread is still held). None: this worker runs no turns,
    # and leaves their rows to one that does.
    turn: Callable[[Work], Awaitable[float | None]] | None = None
    # Ends a turn past its time limit: its reply is stopped with TURN_TOO_LONG and its thread let go.
    end_turn: Callable[[Work, str], Awaitable[None]] | None = None
    # A turn's time limit, from when it was queued, whoever runs it (the setting turn_deadline_seconds).
    turn_limit_s: float = 120.0
    _cache: CompiledCache | None = field(default=None, init=False)

    def cache(self) -> CompiledCache:
        if self._cache is None:
            self._cache = CompiledCache(self.registry, self.ports, SqlJournal(self.tx), self.checkpointer)
        return self._cache


def config(run: RunRow, generation: int | None) -> Json:
    configurable: Json = {"thread_id": run.id, "run_id": run.id, "engine_mode": run.mode}
    if generation is not None:
        configurable["lease_generation"] = generation
    return {"configurable": configurable, "recursion_limit": RECURSION_LIMIT}


def _of_the_old_version(snap: Any, asked: Json) -> bool:
    """Whether this checkpoint was written before the redrive onto another version that `asked` (RunStore.retry's
    row) goes on from."""
    since = asked.get(STARTS_OVER)
    return since is not None and datetime.fromisoformat(snap.created_at) < datetime.fromisoformat(str(since))


def ending(values: Json) -> Json | None:
    """The End node's envelope among the final values, if the run reached one."""
    for key, env in values.items():
        if key.startswith(CHANNEL) and isinstance(env, dict):
            e = cast(Json, env)
            out = e.get("out")
            if e.get("port") == "" and isinstance(out, dict) and "outcome" in out:
                return cast(Json, out)
    return None


# An error as the engine records it, "DocumentNotFound: 404 not_found: File was not found.": the exception's name and
# the service's status and code are for builders, who read them on the step; the run's reason keeps the message.
_ENGINE_PREFIX = re.compile(r"^(?:[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+: )?(?:\d{3} [a-z]+(?:_[a-z]+)*: )?")
_ERROR_CODE = re.compile(r"^[a-z]+(?:_[a-z]+)*$")
# Error codes a step can end with and nothing else, in the words a person reads.
_PLAIN_CODES = {
    "not_found": "it was not found",
    "forbidden": "it was not allowed",
    "unauthorized": "the service did not accept the sign-in",
    "timeout": "it took too long to answer",
    "rate_limited": "the service was busy and asked to wait",
    "model_rate_limited": "the model was busy and asked to wait",
    "budget_exhausted": "the team's model budget ran out",
    "unavailable": "the service could not be reached",
    "service_unavailable": "the service could not be reached",
}


def _age_s(iso: str) -> float:
    """Seconds since an ISO time; 0 for a row with none."""
    if not iso:
        return 0.0
    at = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (datetime.now(UTC) - (at if at.tzinfo else at.replace(tzinfo=UTC))).total_seconds()


def plain_error(text: str) -> str:
    """A step's error as the run's reason reads it: the message without the engine's prefix, a bare code in words."""
    said = _ENGINE_PREFIX.sub("", text.strip()).rstrip(".").strip() or text.strip().rstrip(".")
    if _ERROR_CODE.match(said):
        return _PLAIN_CODES.get(said, said.replace("_", " "))
    return said


class Worker:
    def __init__(self, host: WorkerHost, beat: background.Beat | None = None) -> None:
        """`beat` is the workflow worker's heartbeat, written from this loop's own scope, never a pass's."""
        self.host, self.beat = host, beat
        self.queue = WorkQueue(
            host.tx,
            host.owner,
            host.leases.ttl,
            team_cap=host.team_cap,
            skip_kinds=() if host.turn is not None else (TURN,),
            slots=host.concurrency,
        )
        self.runs = RunStore(host.tx)
        self.definitions = DefinitionStore(host.tx)

    async def run_forever(self, stop: asyncio.Event, poll: float) -> None:
        """Claims rows until `stop` is set, running up to `concurrency` passes at once."""
        slots = asyncio.Semaphore(self.host.concurrency)
        tasks: set[asyncio.Task[None]] = set()
        while not stop.is_set():
            await slots.acquire()
            try:
                work = await self.queue.claim()
            except Exception as e:  # A database blip must not end the worker; the next poll tries again.
                log.exception("engine_claim_failed", error=type(e).__name__)
                if self.beat is not None:
                    await self.beat.failed(e, next_in=poll)
                work = None
            else:
                if work is None and self.beat is not None:
                    waiting = await self._due() if self.beat.write_due() else None
                    await self.beat.ok(0, waiting=waiting, next_in=poll)
            if work is None:
                slots.release()
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), poll)
                continue

            async def one(w: Work = work) -> None:
                try:
                    await self.process(w)
                except Exception as e:  # One run's failure is recorded on the run; the loop goes on.
                    log.exception("engine_process_failed", work=w.id, error=type(e).__name__)
                finally:
                    slots.release()
                # The pass ran in its own task under the run's team; this task is still the loop's scope.
                if self.beat is not None:
                    await self.beat.ok(1, next_in=poll)

            task = asyncio.create_task(one())
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        for t in list(tasks):
            t.cancel()
        # Each cancelled pass gives its claim back before the loop returns (_process); not awaited, the process could
        # exit first and every deploy would count a lapse toward Stuck.
        for t in list(tasks):
            with suppress(asyncio.CancelledError, Exception):
                await t

    async def _due(self) -> int | None:
        try:
            return await self.queue.due()
        except Exception:  # A count the heartbeat cannot read is left out; it is not fatal.
            return None

    async def work_once(self) -> bool:
        """Claims and processes one row; False when there was none. For tests and one-shot runs."""
        work = await self.queue.claim()
        if work is None:
            return False
        await self.process(work)
        return True

    async def process(self, work: Work) -> None:
        """Each pass runs in its own task under the row's tenant, so two runs of different tenants never share one."""

        async def scoped() -> None:
            with self.host.run_scope(work.tenant_id):
                await self._process(work)

        await asyncio.create_task(scoped())

    async def _process(self, work: Work) -> None:
        if work.kind == TURN:
            await self._turn(work)
            return
        run = await self.runs.row(work.run_id)
        # A run whose graph reached its End is done with work, though it may still wait on runs it started: its
        # checkpoints are gone, so a late row (a decided review's deadline) must not start the graph again.
        if run is None or run.status in TERMINAL or run.outcome is not None:
            await self.queue.done(work)
            return
        if self.host.enter_run is not None:
            self.host.enter_run(run)
        # The owner too: a claim given back keeps its attempt count, so a later claim of the row reads the same count.
        lease_run = f"work_{work.id}_{work.attempts}_{self.host.owner}"
        try:
            generation = await self.host.leases.acquire(run.id, lease_run)
        except LeaseBusyError:
            # Another pass holds the run: nothing failed, so the claim goes back without using an attempt.
            await self.queue.give_back(work, 1.0)
            return
        lost = asyncio.Event()
        beat = asyncio.create_task(self._heartbeat(work, run.id, lease_run, lost))
        passing = asyncio.create_task(self._pass(work, run, generation))
        watching = asyncio.create_task(lost.wait())
        try:
            # A lost lease or claim stops the pass where it is: another worker owns the run from here, and every write
            # this one could still make is refused by the fence (checkpoints, run rows, events).
            await asyncio.wait({passing, watching}, return_when=asyncio.FIRST_COMPLETED)
            if not passing.done():
                passing.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await passing
                raise ClaimLostError("the lease or the work claim was taken over mid-pass")
            again = passing.result()
            if again is None:
                await self.queue.done(work)
            elif isinstance(again, str):
                await self.queue.done(work, status=again)
            else:
                await self.queue.give_back(work, again)
        except asyncio.CancelledError:
            # The worker is stopping (a shutdown or a deploy): the claim goes back now, without using an attempt, and
            # the next worker continues from the last checkpoint.
            passing.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await passing
            with suppress(Exception):
                await asyncio.shield(self.queue.give_back(work, 0.0))
            raise
        except RunCancelledError as e:
            # The step under way when the run was cancelled ended and was recorded; the next one did not begin.
            log.info("engine_pass_cancelled", run=run.id, work=work.id, error=str(e))
            await self.queue.done(work, error="run cancelled")
            await self._drop_checkpoints(run.id)
        except (ClaimLostError, LeaseSupersededError) as e:
            log.warning("engine_claim_lost", run=run.id, work=work.id, error=str(e))
        except WriteInDoubtError as e:
            # Whether the write happened is not known yet; never re-sent, the run is tried again later. The step ends
            # the wait itself at its deadline (WriteUncertainError), so no pass count caps it.
            log.warning("engine_write_in_doubt", run=run.id, work=work.id, error=str(e))
            with suppress(LeaseSupersededError):
                await self.runs.update(run.id, generation=generation, status="queued", error=str(e))
                await self.queue.release(work, min(30.0, float(2**work.attempts)), error=str(e))
        except WriteNeedsPersonError as e:
            # Its gateway died and its class cannot settle it: a person decides (Retry reads the gateway again).
            log.warning("engine_write_needs_person", run=run.id, work=work.id, error=e.detail)
            with suppress(LeaseSupersededError):
                message, detail, err = failure_of(e)
                await self._stuck(run, generation, work, message, detail, err=err)
        except WriteUncertainError as e:
            # A write that may have run: the run fails now with the reason, and no pass sends it again.
            log.warning("engine_write_uncertain", run=run.id, work=work.id, error=e.detail)
            with suppress(LeaseSupersededError):
                message, detail, err = failure_of(e)
                await self._fail(run, generation, work, message, detail, err=err)
        except Exception as e:
            # The run's error is what people read on the run page; the technical text goes on the event and the
            # work row (and on the step's own row for a step that failed).
            message, detail, err = failure_of(e)
            log.exception("engine_pass_failed", run=run.id, work=work.id, attempt=work.attempts, code=err.code)
            with suppress(LeaseSupersededError):
                if not code_of(err.code).retryable:
                    # Trying again cannot help (bad input, a rule's refusal, our own fault): it fails now.
                    await self._fail(run, generation, work, message, detail, err=err)
                elif work.attempts < MAX_PASSES:
                    await self.runs.update(
                        run.id, generation=generation, status="queued", error=message, failure=err.wire()
                    )
                    await self.queue.release(work, pass_wait(work.attempts, err.retry_after_seconds), error=detail)
                else:
                    await self._stuck(run, generation, work, message, detail, err=err)
        finally:
            watching.cancel()
            beat.cancel()
            with suppress(asyncio.CancelledError):
                await beat
            await self.host.leases.release(run.id, lease_run)

    async def _turn(self, work: Work) -> None:
        """A chat turn whose own process died: the host continues its thread from the last checkpoint, under the
        claim, renewed here. The time limit counts from when the turn was queued, so a takeover never restarts it."""
        assert self.host.turn is not None
        left = self.host.turn_limit_s - _age_s(work.created_at)
        if left <= 0:
            await self._end_turn(work)
            return
        ended: str | None = None  # how the turn ended when it did not run to its end
        again: float | None = None
        try:
            async with asyncio.TaskGroup() as group:
                renewing = group.create_task(self._renew(work))
                try:
                    again = await asyncio.wait_for(self.host.turn(work), left)
                finally:
                    renewing.cancel()
        except* TimeoutError:
            ended = "late"
        except* asyncio.CancelledError:
            with suppress(Exception):
                await asyncio.shield(self.queue.give_back(work, 0.0))
            raise
        except* Exception as group_failed:
            e = group_failed.exceptions[0]
            log.error("engine_turn_failed", work=work.id, thread=work.run_id, error=type(e).__name__)
            if try_again(e):
                # Another save went first, before the turn went on or as it was recorded: taken again, until its limit.
                again = pass_wait(work.attempts, None)
            else:
                ended = technical(e)
        if ended == "late":
            await self._end_turn(work)
        elif ended is not None:
            await self.queue.done(work, status="failed", error=ended)
        elif again is None:
            await self.queue.done(work)
        else:
            await self.queue.give_back(work, again)

    async def _end_turn(self, work: Work) -> None:
        if self.host.end_turn is not None:
            await self.host.end_turn(work, TURN_TOO_LONG)
        await self.queue.done(work, status="failed", error=TURN_TOO_LONG)

    async def _renew(self, work: Work) -> None:
        while True:
            await asyncio.sleep(self.host.leases.ttl / 3)
            try:
                if not await self.queue.renew(work):
                    log.warning("engine_turn_claim_lost", work=work.id, thread=work.run_id)
                    return
            except Exception as e:  # A blip is tried again at the next beat, as the pass heartbeat does.
                log.warning("engine_turn_renew_failed", work=work.id, error=type(e).__name__)

    async def _heartbeat(self, work: Work, thread_id: str, lease_run: str, lost: asyncio.Event) -> None:
        """Renews the lease and the claim while the pass runs, a long tool call included. A cancel does not stop the
        pass here: the step under way finishes and is journaled, and the next step's journal row is refused
        (RunCancelledError), so no call is cut off mid-flight. A renewal that raises (a database blip) is tried
        again at the next beat: only a lease or claim another worker has taken stops the pass."""
        while True:
            await asyncio.sleep(self.host.leases.ttl / 3)
            try:
                held = await self.host.leases.heartbeat(thread_id, lease_run) and await self.queue.renew(work)
            except Exception as e:
                log.warning("engine_heartbeat_failed", run=thread_id, work=work.id, error=type(e).__name__)
                continue
            if not held:
                log.warning("engine_lease_lost", run=thread_id, work=work.id)
                lost.set()
                return

    async def _event(self, run: RunRow, generation: int, type_: str, node: str | None, data: Any) -> None:
        await self.host.events.append(run.id, run.team_id, type_, node, data, generation=generation)

    async def _fail(
        self, run: RunRow, generation: int, work: Work, message: str, detail: str, *, err: RunError
    ) -> None:
        """Ends the run as failed: `message` for people, `err` as the error model records it, `detail` on its event
        and work row."""
        await self.runs.update(
            run.id, generation=generation, status="failed", error=message, failure=err.wire(), finished_at=now_iso()
        )
        await self._event(run, generation, "failed", None, {"message": message, "detail": detail, "code": err.code})
        await self.queue.done(work, status="failed", error=detail)
        await self._drop_checkpoints(run.id)
        await self.runs.settle_parents(run.id, run.created_by)

    async def _stuck(
        self, run: RunRow, generation: int, work: Work, message: str, detail: str, *, err: RunError
    ) -> None:
        """Pauses the run as Stuck with its last error once its attempts are used: its checkpoints and journal stay,
        so Retry (RunStore.retry) continues it from its last recorded step."""
        await self.runs.update(run.id, generation=generation, status="stuck", error=message, failure=err.wire())
        await self._event(run, generation, "stuck", None, {"message": message, "detail": detail, "code": err.code})
        await self.queue.done(work, status="stuck", error=detail)

    async def _drop_checkpoints(self, run_id: str) -> None:
        """The journal is the record the console reads; an ended run's checkpoints are not needed. A failed delete
        leaves rows behind, which is logged, not fatal."""
        try:
            await self.host.checkpointer.adelete_thread(run_id)
        except Exception as e:
            log.exception("engine_checkpoints_not_deleted", run=run_id, error=type(e).__name__)

    async def _pass(self, work: Work, run: RunRow, generation: int) -> float | SetAside | None:
        """One pass over the run. The seconds after which its row is claimed again, `stuck` when the row waits for
        the run's Retry, or None when it is done."""
        stored = await self.definitions.row(run.workflow_id, run.version)
        if stored is None or stored.digest != run.digest:
            raise RuntimeError(f"{run.workflow_id} version {run.version} is missing or changed under its digest")
        definition = parse(stored.definition)
        graph = self.host.cache().get(definition)
        cfg = config(run, generation)
        saver = self.host.checkpointer
        if hasattr(saver, "araise_fence"):
            # Before the first read: a stalled previous owner's checkpoint writes are refused from here on.
            await saver.araise_fence(run.id, generation)
        snap = await graph.aget_state(cfg)
        if snap.created_at and _of_the_old_version(snap, cast(Json, work.payload or {})):
            # Without it the graph starts over on this version, and every step still recorded returns its record.
            await saver.adelete_thread(run.id)
            snap = await graph.aget_state(cfg)
        graph_input: Any
        if not snap.created_at:
            graph_input = {"input": run.input}
        elif snap.interrupts:
            waiting = snap.interrupts[0]
            if work.kind == "remind":
                # Never a resume: the review keeps waiting, so the graph does not run and the run stays as it is.
                await self._remind(run, generation, work, waiting)
                return None
            if work.kind not in ("resume", "timeout"):
                # A crash left this start at its review, or a Retry found the step still waiting.
                await self._still_waiting(run, generation, waiting, definition, str(snap.created_at))
                return None
            meant = cast(Json, work.payload or {}).get("interruptId")
            asked = cast(Json, work.payload or {})
            here = cast(Json, waiting.value or {})
            other_step = asked.get("node") is not None and asked.get("node") != here.get("node")
            other_pass = asked.get("iteration") is not None and asked.get("iteration") != here.get("iteration")
            if (meant is not None and meant != waiting.id) or other_step or other_pass:
                # Meant for a review the run has left (decided, or timed out first), or for a step it no longer waits
                # at: resuming would decide the next pause.
                log.info("engine_resume_stale", run=run.id, kind=work.kind)
                return None
            if asked.get("resume") == WOKEN and here.get("kind") != "children":
                # A row queued by an engine of another version may carry this for any step, and it answers none.
                await self._still_waiting(run, generation, waiting, definition, str(snap.created_at))
                return None
            pause: Json = {
                "node": here.get("node"),
                "iteration": int(cast("str | int | float", here.get("iteration") or 1)),
                "interruptId": waiting.id,
            }
            if work.kind == "timeout" and (answer := await self.queue.answer(run.id, pause)):
                # Retry puts a set-aside answer back, and this time limit with it.
                return "stuck" if answer == "stuck" else ANSWER_FIRST_S
            if await self._refuse_late(run, pause, asked) and work.kind == "resume":
                return None  # the time limit's own row takes the run on
            if here.get("kind") == "external":
                # Every way a parked step wakes (event, callback, time limit) clears its wait row here too, so the
                # time limit's resume leaves none behind.
                await self.runs.unpark(
                    run.id, str(here.get("node")), int(cast("str | int | float", here.get("iteration") or 1))
                )
            resume = cast(Json, work.payload or {}).get("resume")
            if isinstance(resume, dict):
                # The writes an agent step sent before this pause come from the run's own wait, never from the
                # decision, so the rerun answers them from their records and a decision cannot claim one was sent.
                resume = shown(resume)
                if resume.get("decision") == "approved" and isinstance(here.get(SENT), list):
                    resume = {**resume, SENT: here[SENT]}
            if isinstance(here.get("plan"), dict) and isinstance(resume, dict):
                # An agent step's plan review: the step resumes with the plan the person decided, read from the run's
                # own wait, never from the decision's body.
                resume = {**cast(Json, resume), "plan": here["plan"]}
            graph_input = Command(resume=resume)
        elif work.kind in ("timeout", "remind"):
            return None  # the review was decided before its deadline or its reminder
        elif snap.next:
            graph_input = None  # continue from the last checkpoint
        else:
            await self._finished(run, generation, graph, cfg)
            return None
        await self.runs.update(run.id, generation=generation, status="running", waiting=None)
        await self.runs.settle_parents(run.id, run.created_by)
        await self._event(
            run, generation, "started", None, {"kind": work.kind, "owner": self.host.owner, "generation": generation}
        )
        steps = graph.astream(graph_input, cfg, stream_mode=["tasks", "updates"], durability="sync")
        async for mode, chunk in steps:
            if mode == "tasks":
                phase = "end" if "result" in chunk else "start"
                data: Json = {"phase": phase}
                if phase == "end":
                    data["error"] = chunk.get("error") is not None
                await self._event(run, generation, "node", chunk["name"], data)
        snap = await graph.aget_state(cfg)
        if snap.interrupts:
            await self._opened(run, snap.interrupts[0], asked_at=None)
            await self._waiting(run, generation, snap.interrupts[0], definition)
        else:
            await self._finished(run, generation, graph, cfg)
        return None

    async def _refuse_late(self, run: RunRow, pause: Json, asked: Json) -> bool:
        """Takes back every answer to `pause` that came after its time limit, so none reads as its decision;
        whether `asked`, the payload of the row in hand, is one of them."""
        late = await self.queue.late_answers(run.id, pause)
        for key, answer in late:
            log.info("engine_answer_after_time_limit", run=run.id, key=key)
            # The host first: a worker that stops in between finds the row again and does both.
            if self.host.answer_refused is not None:
                await self.host.answer_refused(run, answer)
            await self.queue.withdraw(key)
        return any(answer == asked for _, answer in late)

    async def _opened(self, run: RunRow, interrupt: Any, *, asked_at: str | None) -> None:
        if self.host.review_opened is not None:
            await self.host.review_opened(run, cast(Json, interrupt.value or {}), asked_at)

    async def _still_waiting(
        self, run: RunRow, generation: int, interrupt: Any, definition: WorkflowDefinition, asked_at: str
    ) -> None:
        await self._opened(run, interrupt, asked_at=asked_at)
        await self._waiting(run, generation, interrupt, definition, asked_at=asked_at)

    async def _waiting(
        self,
        run: RunRow,
        generation: int,
        interrupt: Any,
        definition: WorkflowDefinition,
        *,
        asked_at: str | None = None,
    ) -> None:
        """Records the run as waiting at `interrupt`. `asked_at`: when the step was asked, for one found again."""
        payload = cast(Json, interrupt.value)
        node = str(payload.get("node"))
        iteration = int(cast("str | int | float", payload.get("iteration") or 1))
        waiting = {"node": node, "iteration": iteration, "interruptId": interrupt.id, "payload": payload}
        if payload.get("kind") == "external":
            # A step parked on outside work: the row its event or callback finds it by is written with the
            # waiting state, and the callback's URL and token are derived now, never stored apart from the run.
            seconds = float(cast("str | int | float", payload.get("timeoutSeconds") or 0))
            if self.host.resume_link is not None and Finisher.LINK in definition.finished_by(node, payload):
                waiting["payload"] = payload | {LINK: self.host.resume_link(run, waiting, seconds)}
            opened = datetime.fromisoformat(asked_at).timestamp() if asked_at else time.time()
            wait = {
                "event": payload.get("event"),
                "key": payload.get("key"),
                "dueAt": (opened + seconds) if seconds else None,
            }
            await self.runs.park(run.id, generation=generation, waiting=waiting, wait=wait)
            await self.runs.settle_parents(run.id, run.created_by)
            due = {"title": payload.get("title"), "event": payload.get("event"), "timeoutSeconds": seconds}
            await self._event(run, generation, "waiting_external", node, due)
            if isinstance(asked := payload.get("reading"), dict):
                await self._reading_ended(run, waiting, cast(Json, asked))
            if isinstance(asked := payload.get("split"), dict):
                await self._split_ended(run, waiting, cast(Json, asked))
            if payload.get("after"):
                await self._signed_in_since(run, waiting, payload)
        else:
            await self.runs.update(run.id, generation=generation, status="waiting", waiting=waiting)
            await self.runs.settle_parents(run.id, run.created_by)
            await self._event(run, generation, "waiting_review", node, {"payload": shown(payload)})
        if payload.get("wakeAfterSeconds"):
            # A step paused for a time (Wait; Run workflow's timeout) is woken by delayed work, queued
            # once per step and iteration at the first pause: later pauses of the same step find it.
            await self.queue.enqueue(
                run.id,
                "timeout",
                f"timeout:{run.id}:{node}:{iteration}",
                {"resume": {"timeout": True}, "node": node, "iteration": iteration},
                after_seconds=float(cast("str | int | float", payload["wakeAfterSeconds"])),
            )
        if payload.get("remindEveryHours"):
            await self._next_reminder(run, payload, interrupt.id, 1)
        if payload.get("onTimeout") == "expire":
            hours = payload.get("slaHours")
            if hours is None:
                hours = await self.host.review_hours() if self.host.review_hours is not None else DEFAULT_REVIEW_HOURS
            resume = {"decision": "timeout", "by": "system:sla", "reason": "No decision before the deadline"}
            await self.queue.enqueue(
                run.id,
                "timeout",
                f"timeout:{run.id}:{node}:{iteration}",
                {"resume": resume, "interruptId": interrupt.id},
                after_seconds=float(cast("str | int | float", hours)) * 3600,
            )

    async def _reading_ended(self, run: RunRow, waiting: Json, asked: Json) -> None:
        """A reading that ended between the step's ask and its park posted its event before the wait was written, so
        nothing woke: read it once more now the wait exists, and wake the step if it has ended. An event that wakes it
        as well finds the pause already left, and is dropped."""
        documents = self.host.ports.documents
        if documents is None:
            return
        await self._woken_if_ended(
            run,
            waiting,
            "reading",
            lambda: documents.reading(run.id, str(asked.get("fileId")), ocr=str(asked.get("ocr")), ask=False),
            lambda now: {"status": now.get("status")},
        )

    async def _split_ended(self, run: RunRow, waiting: Json, asked: Json) -> None:
        """The same for a split: one that ended between the step's ask and its park posted split.finished before the
        wait was written. The wake carries the split's id, which the step reads the split by (it never asks again)."""
        documents = self.host.ports.documents
        if documents is None:
            return
        split_id = str(asked.get("splitId"))
        await self._woken_if_ended(
            run,
            waiting,
            "split",
            lambda: documents.split_state(run.id, split_id),
            lambda now: {"splitId": split_id, "status": now.get("status")},
        )

    async def _woken_if_ended(
        self,
        run: RunRow,
        waiting: Json,
        what: str,
        read: Callable[[], Awaitable[Json]],
        event: Callable[[Json], Json],
    ) -> None:
        """Reads what the step waits on once the wait exists, and queues its wake with `event(now)` if it ended (done
        or failed). Queued under a key of the wait, so a read made twice wakes the step once."""
        try:
            now = await read()
        except Exception as e:  # the event or the time limit still wakes the step
            log.warning("engine_recheck_failed", what=what, run=run.id, error=type(e).__name__)
            return
        if now.get("status") not in ("done", "failed"):
            return
        node, iteration, interrupt_id = waiting["node"], waiting["iteration"], waiting["interruptId"]
        await self.queue.enqueue(
            run.id,
            "resume",
            f"{what}:{run.id}:{node}:{iteration}:{interrupt_id}",
            {"resume": {"event": event(now)}, "interruptId": interrupt_id} | {"node": node, "iteration": iteration},
        )

    async def _signed_in_since(self, run: RunRow, waiting: Json, payload: Json) -> None:
        """A sign-in made between the gateway's refusal and the park reported its event before the wait was written, so
        nothing woke: ask the gateway once the wait exists whether that sign-in happened since the refusal (`after`),
        and wake the step if so. Its event arriving as well finds the pause already left, and is dropped."""
        check = getattr(self.host.ports.tools, "signed_in", None)
        if check is None:
            return
        try:
            done = await check(str(payload.get("key")), str(payload.get("after")))
        except Exception as e:  # the sign-in's own event still wakes the step
            log.warning("engine_sign_in_recheck_failed", run=run.id, error=type(e).__name__)
            return
        if not done:
            return
        node, iteration, interrupt_id = waiting["node"], waiting["iteration"], waiting["interruptId"]
        await self.queue.enqueue(
            run.id,
            "resume",
            f"signed-in:{run.id}:{node}:{iteration}:{interrupt_id}",
            {"resume": {"event": {"signedIn": True}}, "interruptId": interrupt_id}
            | {"node": node, "iteration": iteration},
        )

    async def _next_reminder(self, run: RunRow, payload: Json, interrupt_id: str, n: int) -> None:
        """Queues reminder `n` of a waiting review, keyed by it, so a pause found again queues none twice."""
        node, iteration = str(payload.get("node")), int(cast("str | int | float", payload.get("iteration") or 1))
        await self.queue.enqueue(
            run.id,
            "remind",
            f"remind:{run.id}:{node}:{iteration}:{n}",
            {"interruptId": interrupt_id, "node": node, "n": n},
            after_seconds=float(cast("str | int | float", payload["remindEveryHours"])) * 3600 * n
            - self._waited(payload),
        )

    @staticmethod
    def _waited(payload: Json) -> float:
        """Seconds since the review opened, by its `openedAt`; 0 when it has none."""
        opened = payload.get("openedAt")
        if not isinstance(opened, str):
            return 0.0
        at = datetime.fromisoformat(opened.replace("Z", "+00:00"))
        return max(0.0, (datetime.now(UTC) - at).total_seconds())

    async def _remind(self, run: RunRow, generation: int, work: Work, interrupt: Any) -> None:
        """A reminder falls due: recorded when the run still waits at the same review, then the next one queued. A
        review decided since, or a later pause, takes no reminder and queues none."""
        asked = cast(Json, work.payload or {})
        if asked.get("interruptId") != interrupt.id:
            return
        payload = cast(Json, interrupt.value)
        n = int(cast("str | int | float", asked.get("n") or 1))
        node, iteration = str(payload.get("node")), int(cast("str | int | float", payload.get("iteration") or 1))
        if await self.queue.leaving(run.id, interrupt.id, node, iteration):
            return  # decided, but the decision's row is queued behind this one
        reminder: Json = {
            "node": node,
            "iteration": iteration,
            "n": n,
            "title": payload.get("title"),
            "openedAt": payload.get("openedAt"),
            "waitedHours": round(self._waited(payload) / 3600, 2),
        }
        await self._event(run, generation, "reminded", node, reminder)
        if self.host.remind is not None:
            await self.host.remind(run, reminder)
        await self._next_reminder(run, payload, interrupt.id, n + 1)

    async def _why_failed(self, run: RunRow, end: str) -> tuple[str, RunError]:
        """Why a run that reached a failure End failed: the last step that left by a way of failing (error, refused,
        unreadable, timeout) with its own error and how many attempts it took, then where the run ended. With no such
        step the End is the reason, and says so."""
        failing = [
            s
            for s in await self.runs.step_rows(run.id)
            # An attempt a Redrive set aside belongs to an earlier pass; its tries are not this failure's.
            if s.port in FAILING_PORTS and s.node_type != "ops.flow.end" and s.status != "redriven"
        ]
        if not failing:
            said = f"Ended at {end}, an end marked as a failure"
            return said, run_error("ended_as_failure", said, details={"end": end})
        step = failing[-1]
        stored = await self.definitions.row(run.workflow_id, run.version)
        definition: Json = (stored.definition if stored else None) or {}
        nodes = cast(list[Json], definition.get("nodes") or [])
        named = (str(n.get("name")) for n in nodes if n.get("id") == step.node_id and n.get("name"))
        name = next(named, step.node_id)
        out = step.output if isinstance(step.output, dict) else {}
        said = plain_error(str(out.get("reason") or out.get("error") or step.error or step.port))
        tries = sum(1 for s in failing if s.node_id == step.node_id and s.iteration == step.iteration)
        attempts = f" after {tries} attempts" if tries > 1 else ""
        text = f"{name} failed{attempts}: {said}. The run ended at {end}."
        code = str(out.get("code") or "").lower()
        used = out.get("model")
        err = run_error(
            code if code in CODES else PORT_CODES[step.port or "error"],
            text,
            step=step.node_id,
            step_name=name if name != step.node_id else None,
            attempt=tries,
            details={"end": end},
            model=ModelUsed.model_validate(used) if isinstance(used, dict) else None,
        )
        return text, err

    async def _finished(self, run: RunRow, generation: int, graph: Any, cfg: Json) -> None:
        values = cast(Json, (await graph.aget_state(cfg)).values or {})
        end = ending(values) or {}
        outcome = str(end.get("outcome") or "done")
        failed = end.get("result") == "failed"
        why = await self._why_failed(run, str(end.get("name") or "")) if failed else None
        status = await self.runs.finish(
            run.id,
            generation=generation,
            failed=failed,
            outcome=outcome,
            output=end.get("output"),
            error=why[0] if why else None,
            failure=why[1].wire() if why else None,
        )
        await self._event(run, generation, "finished", None, {"outcome": outcome, "status": status})
        await self._drop_checkpoints(run.id)
        await self.runs.settle_parents(run.id, run.created_by)
