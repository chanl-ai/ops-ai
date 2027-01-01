"""Runs: written with their start work row in one transaction, read by the run list and detail."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, ClassVar, cast

import sqlalchemy as sa

from ops_service_kit.http import Json, JsonValue, Out
from ops_service_kit.listing import ListParams
from ops_store import Guarantee
from ops_store.dialect import locked
from ops_store.listing import ListPage, list_page
from ops_store.rows import one, rows
from ops_store.team_scope import acting_team, team_visible

from ..journal import FAILING_PORTS, definitely_not_done, error_of
from .clock import now_iso
from .tables import ENGINE_BUILD, engine_definitions, engine_runs, engine_steps, engine_waits, engine_work
from .tx import Transactions
from .work import WorkQueue

TERMINAL = ("succeeded", "failed", "cancelled")
# The statuses Redrive takes a run back from.
REDRIVABLE = ("failed", "stuck")
# Work queued for the step a run waits at: an answer to it, its time limit and its reminder.
PAUSE_KINDS = ("resume", "timeout", "remind")
# What Retry sends the one kind of step it wakes: one that waits for the runs it started reads them all on every wake
# and takes nothing from the value. To any other step a value is an answer, which only whoever it asked may give.
WOKEN: Json = {"retry": True}
# On the row of a redrive onto another version: when it was made. A checkpoint from before then holds what the old
# version's steps gave, so the pass drops it and starts the graph over.
STARTS_OVER = "startsOver"


@dataclass(frozen=True)
class Repin:
    """A redrive onto another version of the run's workflow: the version and digest the run pins from now on, the
    nodes whose recorded steps run again (definition.changed_since), and that version's nodes and wires
    (WorkflowDefinition.wires)."""

    version: int
    digest: str
    rerun: frozenset[str]
    nodes: frozenset[str]
    wires: frozenset[tuple[str, str, str]]


class StepsChangedError(RuntimeError):
    """The version a redrive would move a run onto changed a step the run cannot do again; the run stays as it is."""


# The most run ids one statement names: under the 2100 parameters SQL Server lets a statement carry.
IDS_PER_QUERY = 1000

# The most runs one bulk redrive or cancel takes; a larger set is narrowed by its filter or sent again.
BULK_LIMIT = 500
# A run that another run's step started names that run in created_by: `run:<parent id>`.
CHILD_PREFIX = "run:"
# What the dedupe key of the work row a Retry or Redrive queues begins with, so a run's tries can be counted.
RETRY_PREFIX = "retry:"


class RunRow(Out):
    """One stored run, as `engine_runs` holds it. The input, output and waiting state stay JSON as stored: the
    waiting state is read, changed and written back, so it is never rebuilt from a model."""

    id: str
    tenant_id: str
    team_id: str
    workflow_id: str
    version: int
    digest: str
    run_key: str
    mode: str
    status: str
    input: JsonValue = None
    outcome: str | None = None
    output: JsonValue = None
    error: str | None = None
    # The error model's record of `error` (ops_contracts.errors.RunError, on the wire's camelCase keys).
    failure: Json | None = None
    # While waiting: {node, iteration, interruptId, payload}; its own model comes later.
    waiting: Json | None = None
    created_by: str
    started_via: str | None = None
    # Unused; kept while engine_runs holds the column, since a row refuses a column its model lacks (Out).
    started_by_approver: bool = False
    created_at: str
    updated_at: str
    finished_at: str | None = None
    # The chat the run was started from and the id of the attempt at a skill step it belongs to; None for any other run.
    chat_id: str | None = None
    chat_step: str | None = None


class ListedRun(RunRow):
    """A run on a list page, with its workflow version's display name (None when that version is gone)."""

    workflow_name: str | None = None


class RunStep(Out):
    """One stored attempt of one node, as `engine_steps` holds it."""

    run_id: str
    node_id: str
    iteration: int
    attempt: int
    tenant_id: str
    status: str
    effects: str
    key: str
    input: JsonValue = None
    port: str | None = None
    output: JsonValue = None
    error: str | None = None
    started_at: str
    finished_at: str | None = None
    # None on a step recorded before node types were kept.
    node_type: str | None = None


class DefinitionGoneError(LookupError):
    """The version a run would pin was deleted before the run could be written."""


class NotLiveError(PermissionError):
    """A live run would pin a version that is not live (a draft, a superseded version, or a paused workflow's), or any
    run would pin a version of an archived workflow (stage `archived`)."""

    def __init__(self, stage: str) -> None:
        super().__init__(f"the version is {stage}, not live")
        self.stage = stage


# The node type of a step that calls one tool (node_types.py), whose journalled input names it as `operation`.
TOOL_NODE = "ops.action.tool"
AGENT_NODE = "ops.ai.agent"


class RunStore:
    # A run and its start row commit together (TRANSACTION); a repeated run key loses on the unique key (CAS).
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.TRANSACTION, Guarantee.CAS})

    def __init__(self, tx: Transactions) -> None:
        self.tx = tx

    async def by_key(self, workflow_id: str, run_key: str) -> RunRow | None:
        q = engine_runs.select().where(
            engine_runs.c.tenant_id == self.tx.tenant(),
            team_visible(engine_runs),
            engine_runs.c.workflow_id == workflow_id,
            engine_runs.c.run_key == run_key,
        )
        async with self.tx.tenant_tx() as c:
            return await one(c, q, RunRow)

    async def row(self, run_id: str) -> RunRow | None:
        """The run as the engine reads it."""
        q = engine_runs.select().where(
            engine_runs.c.id == run_id, engine_runs.c.tenant_id == self.tx.tenant(), team_visible(engine_runs)
        )
        async with self.tx.tenant_tx() as c:
            return await one(c, q, RunRow)

    async def of_chat(self, chat_id: str, *, since: str | None = None, ids: Sequence[str] = ()) -> list[RunRow]:
        """The runs a chat started that its next reply reads: those that have not ended, those that ended at or after
        `since` (when the message before was sent), and those named in `ids` (a plan step's). A run no chat started,
        another chat's or one the caller's team cannot read is never among them, named or not."""
        r = engine_runs
        wanted: list[sa.ColumnElement[bool]] = [r.c.status.not_in(TERMINAL)]
        if since is not None:
            wanted.append(r.c.finished_at >= since)
        if ids:
            wanted.append(r.c.id.in_(list(ids)))
        q = (
            r.select()
            .where(r.c.tenant_id == self.tx.tenant(), team_visible(r), r.c.chat_id == chat_id, sa.or_(*wanted))
            .order_by(r.c.created_at, r.c.id)
        )
        async with self.tx.tenant_tx() as c:
            return await rows(c, q, RunRow)

    async def set_chat_step(self, run_id: str, chat_step: str) -> None:
        """The run belongs to the attempt at a skill step `chat_step` from now on: that attempt's call met it."""
        r = engine_runs
        async with self.tx.tenant_tx() as c:
            await c.execute(
                r.update()
                .where(r.c.id == run_id, r.c.tenant_id == self.tx.tenant(), team_visible(r))
                .values(chat_step=chat_step)
            )

    async def get(self, run_id: str) -> dict[str, Any] | None:
        """row() as a mapping, key for key the stored row; only tests still read it, until they read row()."""
        found = await self.row(run_id)
        return found.model_dump() if found else None

    async def many(self, run_ids: list[str]) -> list[RunRow]:
        """The tenant's runs among `run_ids`, in one query (a step's started children, up to its item limit)."""
        if not run_ids:
            return []
        q = engine_runs.select().where(
            engine_runs.c.id.in_(run_ids), engine_runs.c.tenant_id == self.tx.tenant(), team_visible(engine_runs)
        )
        async with self.tx.tenant_tx() as c:
            return await rows(c, q, RunRow)

    async def list(
        self,
        *,
        workflow_id: str | None = None,
        status: str | None = None,
        team_id: str | None = None,
        limit: int | None = 200,
    ) -> list[RunRow]:
        """The newest runs first, at most `limit` of them; None reads every one (Human Tasks' waiting runs)."""
        q = engine_runs.select().where(engine_runs.c.tenant_id == self.tx.tenant(), team_visible(engine_runs))
        if workflow_id:
            q = q.where(engine_runs.c.workflow_id == workflow_id)
        if status:
            q = q.where(engine_runs.c.status == status)
        if team_id:
            q = q.where(engine_runs.c.team_id == team_id)
        q = q.order_by(engine_runs.c.created_at.desc(), engine_runs.c.id)
        if limit is not None:
            q = q.limit(limit)
        async with self.tx.tenant_tx() as c:
            return await rows(c, q, RunRow)

    async def matching(
        self,
        statuses: tuple[str, ...],
        *,
        workflow_id: str | None = None,
        kind: str | None = None,
        code: str | None = None,
        created_from: str | None = None,
        created_to: str | None = None,
        limit: int = BULK_LIMIT,
    ) -> list[RunRow]:
        """The acting team's runs a bulk action takes, oldest first, at most `limit`: in one of `statuses`, and when
        given on `workflow_id`, created in [`created_from`, `created_to`), and failed with error `kind` or `code` (the
        run's recorded failure; a run with none matches neither)."""
        r = engine_runs
        q = r.select().where(r.c.tenant_id == self.tx.tenant(), team_visible(r), r.c.status.in_(statuses))
        if workflow_id:
            q = q.where(r.c.workflow_id == workflow_id)
        if created_from:
            q = q.where(r.c.created_at >= created_from)
        if created_to:
            q = q.where(r.c.created_at < created_to)
        async with self.tx.tenant_tx() as c:
            found = await rows(c, q.order_by(r.c.created_at, r.c.id), RunRow)
        # The failure is a JSON column; its kind and code are read here, so the query stays portable.
        picked = [
            run
            for run in found
            if (kind is None or (run.failure or {}).get("kind") == kind)
            and (code is None or (run.failure or {}).get("code") == code)
        ]
        return picked[:limit]

    async def page(
        self,
        *,
        workflow_id: str | None = None,
        statuses: list[str] | None = None,
        team_id: str | None = None,
        offset: int = 0,
        limit: int = 25,
    ) -> tuple[list[ListedRun], int, dict[str, int]]:
        """One page of runs, newest first, each with `workflow_name`, plus the total that matches and the count per
        status. The status counts leave the status filter out, so a filter chip shows how many runs choosing it would
        list."""
        base = [engine_runs.c.tenant_id == self.tx.tenant(), team_visible(engine_runs)]
        if workflow_id:
            base.append(engine_runs.c.workflow_id == workflow_id)
        if team_id:
            base.append(engine_runs.c.team_id == team_id)
        where = [*base, engine_runs.c.status.in_(statuses)] if statuses else base
        # Each row carries its workflow version's display name, so a list names the workflow, not its id.
        named = _named(engine_runs)
        rows_q = (
            sa.select(*engine_runs.c, engine_definitions.c.name.label("workflow_name"))
            .select_from(named)
            .where(*where)
            .order_by(engine_runs.c.created_at.desc(), engine_runs.c.id)
        )
        total_q = sa.select(sa.func.count()).select_from(engine_runs).where(*where)
        by_status_q = sa.select(engine_runs.c.status, sa.func.count()).where(*base).group_by(engine_runs.c.status)
        async with self.tx.tenant_tx() as c:
            listed = await rows(c, rows_q.offset(offset).limit(limit), ListedRun)
            total = int((await c.execute(total_q)).scalar_one())
            by_status = {str(k): int(n) for k, n in (await c.execute(by_status_q)).all()}
        return listed, total, by_status

    async def listed(self, params: ListParams, *, workflow_id: str | None = None) -> ListPage:
        """The runs list on the shared contract: the acting team's runs (only `workflow_id`'s when given, for a key
        scoped to one workflow), newest first, then by id, each with `workflow_name`; `status` and `workflowId`
        filter, given once per value; `facets` counts the runs per status and per workflow under the other filters,
        and `labels.workflowId` names each counted workflow."""
        r = engine_runs
        tenant = self.tx.tenant()
        where = [r.c.tenant_id == tenant, team_visible(r)]
        if workflow_id:
            where.append(r.c.workflow_id == workflow_id)
        q = sa.select(*r.c, engine_definitions.c.name.label("workflow_name")).select_from(_named(r)).where(*where)
        async with self.tx.tenant_tx() as c:
            return await list_page(
                c,
                q,
                params,
                search=[engine_definitions.c.name, r.c.id],
                sortable={"createdAt": r.c.created_at, "status": r.c.status},
                default_sort=r.c.created_at.desc(),
                filters={"status": r.c.status, "workflowId": r.c.workflow_id},
                facets={"status": r.c.status, "workflowId": r.c.workflow_id},
                labels={"workflowId": _workflow_names(tenant)},
            )

    async def update(self, run_id: str, *, generation: int | None = None, **values: Any) -> None:
        """`generation`: the writing worker's lease generation, checked in this transaction, so a superseded worker's
        status write is refused. A cancelled run is never written again: a pass still running when it was cancelled
        cannot move it back to running, waiting or succeeded."""
        async with self.tx.tenant_tx() as c:
            await self.tx.check_fence(c, run_id, generation)
            await c.execute(
                engine_runs.update()
                .where(engine_runs.c.id == run_id, engine_runs.c.status != "cancelled")
                .values(**values, updated_at=now_iso())
            )

    async def park(
        self, run_id: str, *, generation: int | None, waiting: dict[str, Any], wait: dict[str, Any] | None = None
    ) -> None:
        """The run waits at a step: its waiting state and, for a step another service finishes, the row a service
        event or a callback finds it by (`wait`: event, key, dueAt), in one transaction, so an event that arrives at
        once already finds the step. A cancelled run is never written again."""
        async with self.tx.tenant_tx() as c:
            await self.tx.check_fence(c, run_id, generation)
            r = engine_runs
            changed = await c.execute(
                r.update()
                .where(r.c.id == run_id, r.c.tenant_id == self.tx.tenant(), team_visible(r), r.c.status != "cancelled")
                .values(status="waiting", waiting=waiting, updated_at=now_iso())
            )
            if wait is None or not changed.rowcount:
                return
            team = (await c.execute(sa.select(r.c.team_id).where(r.c.id == run_id, team_visible(r)))).scalar_one()
            w = engine_waits
            mine = sa.and_(
                w.c.tenant_id == self.tx.tenant(),
                w.c.run_id == run_id,
                w.c.node_id == waiting["node"],
                w.c.iteration == waiting["iteration"],
                team_visible(w),
            )
            await c.execute(w.delete().where(mine))
            await c.execute(
                w.insert().values(
                    tenant_id=self.tx.tenant(),
                    team_id=team,
                    run_id=run_id,
                    node_id=waiting["node"],
                    iteration=waiting["iteration"],
                    interrupt_id=waiting["interruptId"],
                    event=str(wait.get("event") or ""),
                    wait_key=str(wait.get("key") or ""),
                    due_at=wait.get("dueAt"),
                    created_at=now_iso(),
                )
            )

    async def waits_for(self, event: str, key: str) -> list[dict[str, Any]]:
        """The steps of the acting team parked on `event` with correlation key `key`."""
        w = engine_waits
        q = w.select().where(
            w.c.tenant_id == self.tx.tenant(), w.c.event == event, w.c.wait_key == key, team_visible(w)
        )
        async with self.tx.tenant_tx() as c:
            return [dict(m) for m in (await c.execute(q)).mappings()]

    async def waits_due(self, run_ids: list[str]) -> dict[str, str]:
        """When each waiting step of these runs stops waiting, by `<run id>:<node id>:<iteration>`, for the acting
        team: one query per `IDS_PER_QUERY` runs, so a list of tasks does not read them one run at a time. A step
        that waits without a limit, or whose limit ends past the last calendar date, is left out."""
        w = engine_waits
        out: dict[str, str] = {}
        for at in range(0, len(run_ids), IDS_PER_QUERY):
            q = sa.select(w.c.run_id, w.c.node_id, w.c.iteration, w.c.due_at).where(
                w.c.tenant_id == self.tx.tenant(),
                w.c.run_id.in_(run_ids[at : at + IDS_PER_QUERY]),
                w.c.due_at.is_not(None),
                team_visible(w),
            )
            async with self.tx.tenant_tx() as c:
                for run_id, node, iteration, due in (await c.execute(q)).all():
                    try:
                        at_time = datetime.fromtimestamp(float(due), UTC).isoformat(timespec="milliseconds")
                    except (OverflowError, ValueError, OSError):
                        # A limit that ends past the last calendar date has no date to show.
                        continue
                    out[f"{run_id}:{node}:{iteration}"] = at_time.replace("+00:00", "Z")
        return out

    async def unpark(self, run_id: str, node: str, iteration: int) -> bool:
        """Deletes a step's wait row; whether there was one. Every resume path calls it, so a later wait of the same
        step starts clean and an event for a finished wait finds nothing."""
        w = engine_waits
        async with self.tx.tenant_tx() as c:
            gone = await c.execute(
                w.delete().where(
                    w.c.tenant_id == self.tx.tenant(),
                    w.c.run_id == run_id,
                    w.c.node_id == node,
                    w.c.iteration == iteration,
                    team_visible(w),
                )
            )
        return bool(gone.rowcount)

    async def finish(
        self,
        run_id: str,
        *,
        generation: int | None,
        failed: bool,
        outcome: str,
        output: Any,
        error: str | None,
        failure: Json | None = None,
    ) -> str:
        """Records the End the run's graph reached and returns the status written. A failure End fails the run. A
        run whose graph ended while runs it started are still going is not done: it reads waiting while one of them
        waits on a person, else running, and succeeds when the last one ends (settle_parents)."""
        r = engine_runs
        at = now_iso()
        async with self.tx.tenant_tx() as c:
            await self.tx.check_fence(c, run_id, generation)
            mine = sa.and_(
                r.c.id == run_id, r.c.tenant_id == self.tx.tenant(), team_visible(r), r.c.status != "cancelled"
            )
            await c.execute(locked(sa.select(r.c.id).where(mine), r))
            status = "failed" if failed else (await self._children_left(c, run_id) or "succeeded")
            done = status in TERMINAL
            await c.execute(
                r.update()
                .where(mine)
                .values(
                    status=status,
                    outcome=outcome,
                    output=output,
                    error=error,
                    failure=failure,
                    waiting=None,
                    finished_at=at if done else None,
                    updated_at=at,
                )
            )
        return status

    async def settle_ended(self, run_id: str) -> bool:
        """A run whose own graph ended (outcome set) and is not yet done takes the status the runs it started leave
        it: waiting or running while one goes on, succeeded once none does. Its Stuck reason, if any, is cleared.
        False when it changed nothing (already settled, cancelled or failed)."""
        r = engine_runs
        at = now_iso()
        async with self.tx.tenant_tx() as c:
            mine = sa.and_(r.c.id == run_id, r.c.tenant_id == self.tx.tenant(), team_visible(r))
            found = (await c.execute(locked(sa.select(r).where(mine), r))).first()
            if found is None or found.outcome is None or found.status in TERMINAL:
                return False
            status = await self._children_left(c, run_id) or "succeeded"
            if status == found.status:
                return False
            finished = at if status in TERMINAL else None
            await c.execute(
                r.update()
                .where(mine)
                .values(status=status, error=None, failure=None, finished_at=finished, updated_at=at)
            )
        return True

    async def settle_parents(self, run_id: str, created_by: str) -> None:
        """After run `run_id`, started by `created_by`, changed status: the run that started it, once its own graph
        has ended (its outcome is set), takes the status its unfinished runs leave it, and succeeds when none is left;
        then the same for that run's parent. The parent row is locked, so two runs ending at once cannot both leave it
        unsettled. A parent paused at a Run workflow step waiting for its children is woken instead: one resume per
        change of a child's status, keyed so settling twice queues it once, naming the step rather than the pause."""
        r = engine_runs
        here, by = run_id, created_by
        while by.startswith(CHILD_PREFIX):
            parent_id = by[len(CHILD_PREFIX) :]
            at = now_iso()
            wake: tuple[str, str, str | None] | None = None
            async with self.tx.tenant_tx() as c:
                mine = sa.and_(r.c.id == parent_id, r.c.tenant_id == self.tx.tenant(), team_visible(r))
                query = locked(cast(sa.Select[Any], sa.select(r.c.status, r.c.outcome, r.c.waiting)).where(mine), r)
                found = (await c.execute(query)).first()
                if found is None or found.status in TERMINAL:
                    return
                if found.outcome is None:
                    waiting = cast(dict[str, Any], found.waiting or {})
                    waits = cast(dict[str, Any], waiting.get("payload") or {})
                    if waits.get("kind") != "children":
                        return
                    child = here
                    mine_child = sa.and_(r.c.id == child, r.c.tenant_id == self.tx.tenant(), team_visible(r))
                    now = await c.scalar(sa.select(r.c.status).where(mine_child))
                    # The pause it wakes, by interrupt id: a wake for one pass of the step never resumes a later one.
                    pause = cast(str | None, waiting.get("interruptId"))
                    wake = (f"children:{parent_id}:{child}:{now}", str(waits.get("node")), pause)
                else:
                    status = await self._children_left(c, parent_id) or "succeeded"
                    if status == found.status:
                        return
                    finished = at if status in TERMINAL else None
                    await c.execute(r.update().where(mine).values(status=status, finished_at=finished, updated_at=at))
            if wake is not None:
                key, node, interrupt_id = wake
                payload = {"resume": {"child": here}, "node": node, "interruptId": interrupt_id}
                await WorkQueue(self.tx, owner="settle", ttl=0).enqueue(parent_id, "resume", key, payload)
                return
            parent = await self.row(parent_id)
            if parent is None:
                return
            here, by = parent.id, parent.created_by

    async def children(self, parent_run_id: str, key_prefix: str, *, outputs: bool = False) -> list[dict[str, Any]]:
        """The runs `parent_run_id` started under keys beginning `key_prefix`, in one read on the parent index, each
        with the item index its key ends with, in item order. Outputs are read only when asked: a step waiting
        on many children reads their states on every wake and their outputs once, when it goes on."""
        r = engine_runs
        columns = [r.c.id, r.c.status, r.c.outcome, r.c.run_key, *([r.c.output] if outputs else [])]
        q = sa.select(*columns).where(
            r.c.tenant_id == self.tx.tenant(),
            team_visible(r),
            r.c.created_by == f"{CHILD_PREFIX}{parent_run_id}",
            r.c.run_key.startswith(key_prefix, autoescape=True),
        )
        async with self.tx.tenant_tx() as c:
            rows = (await c.execute(q)).mappings().all()
        found = [
            {
                "index": int(str(row["run_key"])[len(key_prefix) :]),
                "runId": str(row["id"]),
                "status": str(row["status"]),
                "outcome": row["outcome"],
                "output": row["output"] if outputs else None,
            }
            for row in rows
        ]
        return sorted(found, key=lambda x: x["index"])

    async def _children_left(self, c: Any, run_id: str) -> str | None:
        """waiting when a run this one started waits on a person, running when one is otherwise unfinished. Each is
        an EXISTS on (tenant_id, created_by, status), so a parent with many runs is not reread on every change. It
        stands in the WHERE, since SQL Server takes no EXISTS in a select list."""
        r = engine_runs
        mine = sa.and_(r.c.tenant_id == self.tx.tenant(), team_visible(r), r.c.created_by == f"{CHILD_PREFIX}{run_id}")
        for status, among in (("waiting", ["waiting"]), ("running", ["queued", "running"])):
            if await c.scalar(sa.select(sa.literal(1)).where(sa.exists().where(mine, r.c.status.in_(among)))):
                return status
        return None

    async def cancel(self, run_id: str, *, reason: str = "by_user") -> tuple[RunRow | None, bool]:
        """Cancels a run that has not ended: status cancelled with `reason` as its outcome, its waiting step cleared
        (which withdraws its review), and its queued work dropped so no worker starts it. A worker already in a pass
        finishes and journals the step under way, and the next step's journal row is refused (SqlJournal.begin).
        Returns (run, changed); changed is False for a run that had already ended, which is returned as it is."""
        at = now_iso()
        r, w = engine_runs, engine_work
        async with self.tx.tenant_tx() as c:
            mine = sa.and_(r.c.id == run_id, r.c.tenant_id == self.tx.tenant(), team_visible(r))
            found = (await c.execute(locked(sa.select(r.c.status).where(mine), r))).first()
            if found is None:
                return None, False
            changed = found.status not in TERMINAL
            if changed:
                await c.execute(
                    r.update()
                    .where(mine)
                    .values(status="cancelled", outcome=reason, waiting=None, finished_at=at, updated_at=at)
                )
                await c.execute(
                    w.update()
                    .where(w.c.run_id == run_id, w.c.tenant_id == self.tx.tenant(), w.c.status == "queued")
                    .values(status="done", error=f"run cancelled ({reason})")
                )
                # A step parked on a person has nothing left to wait for; the run page prints the status as stored.
                s = engine_steps
                await c.execute(
                    s.update()
                    .where(s.c.run_id == run_id, s.c.tenant_id == self.tx.tenant(), s.c.status == "waiting")
                    .values(status="withdrawn", finished_at=at)
                )
        return await self.row(run_id), changed

    async def retry(
        self,
        run_id: str,
        *,
        statuses: tuple[str, ...] = ("stuck",),
        failed_step: bool = False,
        onto: Repin | None = None,
    ) -> tuple[RunRow | None, bool]:
        """Queues a Stuck run again under the current engine build. What was queued for the step it waits at goes back
        as it was: the answer a person or a system gave, the step's time limit and its reminder, each due when it was.
        One new row goes on after them. It finds a step with no answer still waiting and leaves it so; only a step that
        waits for the runs it started is woken. A run that waits at no step continues from its last checkpoint, where
        recorded steps return their record and a write reconciles by its last attempt's key, so nothing is sent twice.
        With `onto`, a run that waits at no step starts over on that version, where each step still recorded returns
        its record; StepsChangedError when that version changed a step the run cannot do again.
        Returns (run, changed); changed is False for a run whose status is not in `statuses`."""
        at = now_iso()
        r, w = engine_runs, engine_work
        async with self.tx.tenant_tx() as c:
            mine = sa.and_(r.c.id == run_id, r.c.tenant_id == self.tx.tenant(), team_visible(r))
            found = (await c.execute(locked(sa.select(r).where(mine), r))).first()
            if found is None:
                return None, False
            if found.status not in statuses:
                return await self.row(run_id), False
            if failed_step and found.status == "failed":
                await self._set_aside_failed_step(c, found)
            moved: dict[str, int | str] = {}
            starts_over = False
            if onto is not None:
                starts_over = await self._starts_over(c, found, onto)
                await self._set_aside_nodes(c, run_id, onto.rerun)
                moved = {"version": onto.version, "digest": onto.digest}
            await c.execute(
                r.update()
                .where(mine)
                .values(
                    status="queued", error=None, failure=None, outcome=None, finished_at=None, updated_at=at, **moved
                )
            )
            mine_too = sa.and_(w.c.run_id == run_id, w.c.tenant_id == self.tx.tenant())
            if onto is not None:
                await self._forget_pauses(c, mine_too, run_id, onto.rerun)
            still_open = sa.and_(mine_too, w.c.status.in_(("stuck", "queued")))
            found_work = (await c.execute(sa.select(w.c.id, w.c.kind, w.c.payload).where(still_open))).all()
            wakes = [cast(Json, x.payload) for x in found_work if cast(Json, x.payload or {}).get("resume") == WOKEN]
            # A run that starts over asks again under new interrupts, so nothing queued for the old ones fits.
            back = [x.id for x in found_work if x.kind in PAUSE_KINDS and x.payload not in wakes and not starts_over]
            # Only the rows read above: an answer may arrive while this runs, and a pause takes one answer.
            replaced = [x.id for x in found_work if x.id not in back]
            again = {"status": "queued", "error": None, "attempts": 0, "lapses": 0, "build": ENGINE_BUILD}
            await c.execute(
                w.update()
                .where(mine_too, w.c.id.in_(replaced))
                .values(status="done", error="replaced by Retry", lease_expires_at=None)
            )
            await c.execute(w.update().where(mine_too, w.c.id.in_(back)).values(**again, lease_expires_at=None))
        waiting = cast(Json, found.waiting or {})
        queue = WorkQueue(self.tx, owner="retry", ttl=0)
        # The run names no step after a failure in the pass that woke it; the wake it was given still does.
        wake = next((x for x in wakes if x.get("kind") == "children"), None)
        if cast(Json, waiting.get("payload") or {}).get("kind") == "children":
            wake = {"resume": WOKEN, "kind": "children"} | {k: waiting.get(k) for k in ("node", "iteration")}
        if wake is not None and not starts_over:
            await queue.enqueue(run_id, "resume", f"{RETRY_PREFIX}{run_id}:{at}", wake)
        else:
            # A redrive whose own row never ran hands its start over to the Retry that replaces it.
            before = [cast(Json, x.payload or {}).get(STARTS_OVER) for x in found_work]
            since = at if starts_over else next((b for b in before if b), None)
            await queue.enqueue(
                run_id, "retry", f"{RETRY_PREFIX}{run_id}:{at}", {STARTS_OVER: since} if since else None
            )
        return await self.row(run_id), True

    async def redrive(self, run_id: str, *, onto: Repin | None = None) -> tuple[RunRow | None, bool]:
        """Queues a Failed or Stuck run again from its failed step, on the version it pinned (the run row keeps it;
        a later publish is never read), or with `onto` on that version instead, its changed nodes set aside. A failed
        run's checkpoints are gone, so its pass starts the graph over: every step the journal recorded returns its
        record instead of running, the failed step takes its next attempt, and a write whose outcome was unknown
        reconciles by its last key before any second send."""
        return await self.retry(run_id, statuses=REDRIVABLE, failed_step=True, onto=onto)

    async def _starts_over(self, c: Any, run: Any, onto: Repin) -> bool:
        """Whether the run goes through its steps again on `onto`: every run that waits at no step does. One that
        waits goes on from there, so there `onto` may differ only in what comes after. A step that asked a person
        must be the same in either case: its answer, and what an agent step sent before it asked, belong to what was
        asked. So must an agent step a Stuck run has finished: on its own version the run never does that step again,
        and the step may have sent something that needed no approval. StepsChangedError when `onto` changed one of
        these, gave it another id or removed it."""
        s, w = engine_steps, engine_work
        cols = (s.c.node_id, s.c.node_type, s.c.status, s.c.port, s.c.effects)
        of_run = sa.and_(s.c.run_id == run.id, s.c.tenant_id == self.tx.tenant())
        steps = (await c.execute(sa.select(*cols).where(of_run))).all()
        answers = sa.select(w.c.kind, w.c.payload, w.c.dedupe_key).where(
            w.c.run_id == run.id, w.c.tenant_id == self.tx.tenant(), w.c.kind == "resume"
        )
        asked = {
            str(x.node_id)
            for x in steps
            if (x.effects == "human" and x.port) or (x.status == "waiting" and _asks_a_person(x))
        }
        for x in (await c.execute(answers)).all():
            if cast(Json, cast(Json, x.payload or {}).get("payload") or {}).get("kind") == "review":
                asked.add(str(_pause_node(run.id, x)))
        stuck = run.status == "stuck"
        waits = stuck and any(x.status == "waiting" for x in steps)
        acted = {str(x.node_id) for x in steps if x.node_type == AGENT_NODE and x.port and x.status != "redriven"}
        stays = asked | (acted if stuck else set[str]()) | {str(x.node_id) for x in steps if waits}
        # The way out a finished step took is behind a waiting run: a step put there would never run.
        taken = {(x.node_id, x.port) for x in steps if waits and x.port and x.status != "redriven"}
        passed = {target for source, port, target in onto.wires if (source, port) in taken}
        if (passed | stays) & onto.rerun or stays - onto.nodes:
            raise StepsChangedError(f"version {onto.version} changed a step run {run.id} cannot do again")
        return not waits

    async def _set_aside_nodes(self, c: Any, run_id: str, node_ids: frozenset[str]) -> None:
        """Every recorded attempt of these nodes stops standing, so each runs again on the new version. A write is
        made a dangling write (status error, no port) rather than set aside: it may have acted, so the wrapper
        reconciles it by its key at the gateway, which answers with what it did instead of sending it twice."""
        if not node_ids:
            return
        s = engine_steps
        mine = sa.and_(s.c.run_id == run_id, s.c.tenant_id == self.tx.tenant(), s.c.node_id.in_(sorted(node_ids)))
        standing = sa.and_(mine, s.c.port.is_not(None), s.c.status.in_(("ok", "error")))
        await c.execute(s.update().where(standing, s.c.effects == "write").values(status="error", port=None))
        await c.execute(s.update().where(standing, s.c.effects != "write").values(status="redriven"))

    async def _forget_pauses(self, c: Any, mine: Any, run_id: str, node_ids: frozenset[str]) -> None:
        """Drops what is still queued for the pauses of these nodes and frees the keys of all of it, decided pauses
        included: each node pauses again under the same key, and takes a new answer, time limit and reminder. A
        dropped answer decided nothing, so it is listed as no decision (WorkQueue.withdraw does the same)."""
        w = engine_work
        cols = (w.c.id, w.c.kind, w.c.status, w.c.payload, w.c.dedupe_key)
        found = (await c.execute(sa.select(*cols).where(mine, w.c.kind.in_(PAUSE_KINDS)))).all()
        for x in found:
            if _pause_node(run_id, x) not in node_ids:
                continue
            values: dict[str, Any] = {"dedupe_key": f"replaced:{x.id}"}
            if x.status in ("stuck", "queued"):
                values |= {"status": "done", "error": "replaced by Redrive", "lease_expires_at": None}
                values |= {"kind": "refused"} if x.kind == "resume" else {}
            await c.execute(w.update().where(mine, w.c.id == x.id).values(**values))

    async def _set_aside_failed_step(self, c: Any, run: Any) -> None:
        """Sets the failed step's recorded failing attempt aside, in the redrive's own transaction. Every recorded port
        is returned on a re-run (compiler.recorded), so without this a step that left by its error or refused port
        returns that record and the run walks to the same failure End without running it. A definite answer is marked
        `redriven` and the step takes its next attempt. A write is set aside only when its recorded error proves it did
        nothing (journal.definitely_not_done); any other write (its timeout port, a 5xx, a plugin failure, an unknown
        code) may have run, so it is made a dangling write instead (status error, no port): the wrapper reconciles it by
        its key before any second send. An attempt with no port is left as it is, for the same reason. The step is the
        one the run's failure names, at its latest iteration and attempt; a failure that names no step (a run failed
        before the record existed) sets one aside only when the run ended at a failure End, at its last failing step,
        as the worker's reason names it."""
        s = engine_steps
        mine = sa.and_(s.c.run_id == run.id, s.c.tenant_id == self.tx.tenant())
        failure = cast(Json | None, run.failure) or {}
        step = cast(Json | None, failure.get("step")) or {}
        if step.get("id"):
            named = sa.and_(mine, s.c.node_id == str(step["id"]))
            latest = (s.c.iteration.desc(), s.c.attempt.desc())
        elif run.outcome is not None:
            named = sa.and_(mine, s.c.port.in_(FAILING_PORTS))
            latest = (s.c.started_at.desc(), s.c.iteration.desc(), s.c.attempt.desc())
        else:
            return
        cols = (s.c.node_id, s.c.iteration, s.c.attempt, s.c.port, s.c.effects, s.c.status, s.c.output)
        last = (await c.execute(sa.select(*cols).where(named).order_by(*latest).limit(1))).first()
        if last is None or last.port not in FAILING_PORTS or last.status not in ("ok", "error"):
            return
        row = sa.and_(
            mine,
            s.c.node_id == last.node_id,
            s.c.iteration == last.iteration,
            s.c.attempt == last.attempt,
            # Unchanged since it was read: a worker that recorded the step since keeps its record.
            s.c.status == last.status,
            s.c.port == last.port,
        )
        done = last.port == "refused" or (last.port == "error" and definitely_not_done(error_of(last.output)))
        if last.effects == "write" and not done:
            await c.execute(s.update().where(row).values(status="error", port=None))
        else:
            await c.execute(s.update().where(row).values(status="redriven"))

    async def step_rows(self, run_id: str) -> list[RunStep]:
        """Every attempt of every node, in the order they started."""
        q = (
            engine_steps.select()
            .where(engine_steps.c.run_id == run_id, engine_steps.c.tenant_id == self.tx.tenant())
            .order_by(engine_steps.c.started_at, engine_steps.c.node_id, engine_steps.c.attempt)
        )
        async with self.tx.tenant_tx() as c:
            return await rows(c, q, RunStep)

    async def steps(self, run_id: str) -> list[dict[str, Any]]:
        """step_rows() as mappings; only tests still read it, and it goes once they read step_rows()."""
        return [s.model_dump() for s in await self.step_rows(run_id)]

    async def steps_of(self, run_ids: list[str]) -> dict[str, list[RunStep]]:
        """step_rows() for each of these runs in one query, so a list of runs does not read them one run at a time."""
        if not run_ids:
            return {}
        s = engine_steps
        q = (
            s.select()
            .where(s.c.run_id.in_(run_ids), s.c.tenant_id == self.tx.tenant())
            .order_by(s.c.started_at, s.c.node_id, s.c.attempt)
        )
        out: dict[str, list[RunStep]] = {r: [] for r in run_ids}
        async with self.tx.tenant_tx() as c:
            for step in await rows(c, q, RunStep):
                out[step.run_id].append(step)
        return out

    async def last_tool_output(self, team_id: str, tool: str, *, scan: int = 200) -> JsonValue | None:
        """The answer `tool` gave the newest finished tool step of one of `team_id`'s live runs, for a try's sample:
        a live run's call reached the system, where a test run's may have been a mock's answer. Only the newest `scan`
        tool steps are read, so a tool not called lately has none; another team's runs are never read."""
        s, r = engine_steps, engine_runs
        q = (
            sa.select(s.c.input, s.c.output)
            .select_from(s.join(r, sa.and_(r.c.id == s.c.run_id, r.c.tenant_id == s.c.tenant_id)))
            .where(
                s.c.tenant_id == self.tx.tenant(),
                r.c.team_id == team_id,
                r.c.mode == "live",
                s.c.node_type == TOOL_NODE,
                s.c.status == "ok",
                s.c.output.is_not(None),
            )
            .order_by(s.c.finished_at.desc())
            .limit(scan)
        )
        async with self.tx.tenant_tx() as c:
            for row in (await c.execute(q)).mappings():
                given = row["input"]
                if isinstance(given, dict) and cast(Json, given).get("operation") == tool:
                    return cast(JsonValue, row["output"])
        return None

    async def work(self, run_id: str) -> list[dict[str, Any]]:
        q = (
            engine_work.select()
            .where(engine_work.c.run_id == run_id, engine_work.c.tenant_id == self.tx.tenant())
            .order_by(engine_work.c.id)
        )
        async with self.tx.tenant_tx() as c:
            return [dict(r) for r in (await c.execute(q)).mappings()]

    async def ends(self, run_ids: list[str]) -> dict[str, str]:
        """The End each of these runs finished at, by node id, in one query, so a list of runs names how each ended
        without reading its steps; a run with no End step (it has not ended, or ended before node types were kept) is
        left out."""
        if not run_ids:
            return {}
        s = engine_steps
        q = (
            sa.select(s.c.run_id, s.c.node_id)
            .where(s.c.tenant_id == self.tx.tenant(), s.c.node_type == "ops.flow.end", s.c.run_id.in_(run_ids))
            .order_by(s.c.started_at)
        )
        async with self.tx.tenant_tx() as c:
            # Oldest first, so the last End a run reached wins.
            return {str(run_id): str(node_id) for run_id, node_id in (await c.execute(q)).all()}

    async def resumes(self, run_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        """Each run's decided Human Tasks, oldest first: the resume payloads the decide route queued, for every run in
        one query, so a list of runs does not read them one run at a time."""
        if not run_ids:
            return {}
        w = engine_work
        q = (
            sa.select(w.c.run_id, w.c.payload)
            .where(w.c.tenant_id == self.tx.tenant(), w.c.kind == "resume", w.c.run_id.in_(run_ids))
            .order_by(w.c.created_at, w.c.id)
        )
        out: dict[str, list[dict[str, Any]]] = {}
        async with self.tx.tenant_tx() as c:
            for run_id, payload in (await c.execute(q)).all():
                out.setdefault(str(run_id), []).append(dict(payload or {}))
        return out


def _asks_a_person(step: Any) -> bool:
    """Whether a waiting step waits for a person: an agent step pauses only for a review."""
    return step.effects == "human" or step.node_type == AGENT_NODE


def _pause_node(run_id: str, work: Any) -> str | None:
    """The node whose pause a queued answer, time limit or reminder is for: named in its payload, or for a review's
    time limit in its key, `timeout:{run}:{node}:{iteration}`."""
    payload = cast(Json, work.payload or {})
    node = payload.get("node") or cast(Json, payload.get("payload") or {}).get("node")
    if node is None and work.kind == "timeout":
        node = str(work.dedupe_key).removeprefix(f"timeout:{run_id}:").rpartition(":")[0]
    return str(node) if node else None


def _workflow_names(tenant: str) -> sa.Select[str, str]:
    """(workflow id, name) of each workflow's newest version the acting team may see, as the workflows list names it
    (`store/definition_list.py` in agents-service): each version carries its own team."""
    d, newer = engine_definitions, engine_definitions.alias("newer")
    team = acting_team()
    seen: list[sa.ColumnElement[bool]] = [d.c.tenant_id == tenant]
    later: list[sa.ColumnElement[bool]] = [
        newer.c.tenant_id == d.c.tenant_id,
        newer.c.workflow_id == d.c.workflow_id,
        newer.c.version > d.c.version,
    ]
    if team is not None:
        seen.append(sa.or_(d.c.team_id == team, d.c.team_id.is_(None)))
        later.append(sa.or_(newer.c.team_id == team, newer.c.team_id.is_(None)))
    return sa.select(d.c.workflow_id, d.c.name).where(*seen, ~sa.exists().where(*later))


def _named(runs: sa.Table) -> sa.Join:
    """Runs joined to their workflow version, so a list names the workflow, not its id."""
    d = engine_definitions
    return runs.outerjoin(
        d,
        sa.and_(
            d.c.tenant_id == runs.c.tenant_id, d.c.workflow_id == runs.c.workflow_id, d.c.version == runs.c.version
        ),
    )
