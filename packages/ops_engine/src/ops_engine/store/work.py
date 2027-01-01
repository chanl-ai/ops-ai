"""The work queue on engine_work. A worker claims one row at a time past row-level security (it does not know the
tenant yet), skipping rows another worker holds (SKIP LOCKED on PostgreSQL, READPAST on SQL Server, `ops_store.dialect`)
so two workers never take one row, then does the work under the row's tenant. A claim lasts `ttl` seconds unless
renewed; a dead worker's claim lapses and the row is claimed again with its attempt count raised.

Fair claim (workflow-runner.md section 5). Each row carries its run's team, a priority and a concurrency key (the team
when none is set). With `team_cap` set, a key whose rows already run on `team_cap` live claims is skipped, so one
team at its cap never holds back another, and among the rest the oldest row of the highest priority goes first, read
in the order of one index (ix_engine_work_claim) rather than sorted per claim. Only claimed rows with a live lease
count; a run waiting for a person, an event or a timer has no claimed row and takes no slot. The cap is exact: the
last check runs under a lock on the key (`ops_store.dialect.lock_key`). A key's chat replies and its runs are counted
apart, each up to the cap: a batch never refuses the team's chat, and a workflow a reply starts never waits for the
place that reply holds.

With `slots` set (a worker's places), two more rules hold with or without a cap. A key holding half of this worker's
places is passed over while another key has a row to take (the rule `ops_store.jobs` uses), and a key alone in the
queue may fill them all. Batch rows queue below everything else (BATCH_PRIORITY), and a worker of 3 places or more
that runs none takes one before another run, so single runs that keep arriving never hold a batch still. That place
gives way to a waiting chat reply and to the half-a-worker rule.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, cast

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from ops_service_kit.http import Json
from ops_store import Guarantee
from ops_store.dialect import claim as claim_rows
from ops_store.dialect import lock_key
from ops_store.jobs import MAX_LAPSES
from ops_store.team_scope import any_team

from .clock import db_now, now_iso
from .tables import ENGINE_BUILD, engine_runs, engine_work
from .tx import CLAIM_WORK, Transactions

# MAX_LAPSES (ops_store.jobs, one limit for every queue): a row whose claim lapsed more often is not claimed again; its
# run kills the worker that takes it, and the run reconciler marks it Stuck with that reason.
# Keys a claim passes over when each fills while it waits for its lock, before it gives up until the next poll.
CAP_TRIES = 3
# Rows a claim reads before it locks one; another claim holding them all at once is what makes it come back empty.
CANDIDATES = 16
# A chat reply's kind of row: its run_id is the thread, its payload names the turn. The host runs it (worker.py).
TURN = "turn"
# Higher goes first. A person waits on a reply; nobody waits on one row of a batch.
TURN_PRIORITY, RUN_PRIORITY, BATCH_PRIORITY = 10, 0, -10
# When an answer was queued and when a time limit falls due, in their rows' payloads, by the database's clock.
# `available_at` starts as the same moment and moves each time a row is put back, so it cannot tell which came first.
DUE = "due"
# Places a worker needs before it keeps one for a batch row; with fewer, that row would hold half of them or more.
BATCH_PLACE_FROM = 3


# What a cap counts: the tenant, the key and whether the row is a chat reply (1) or a run's (0).
CapKey = tuple[str, str, int]


@dataclass(frozen=True)
class Work:
    id: int
    tenant_id: str
    run_id: str
    kind: str
    payload: Any
    attempts: int
    claimed_by: str
    created_at: str = ""


@dataclass(frozen=True)
class TimeLimit:
    """A waiting step's time limit that no pass has used yet."""

    due: float
    passed: bool

    def before(self, answer: Json) -> bool:
        """Whether it fell due before `answer` (a resume row's payload) was queued. An answer that names no moment
        was queued by an engine without one, and counts."""
        at = answer.get(DUE)
        return isinstance(at, int | float) and at >= self.due


class WorkQueue:
    # SKIP LOCKED claims (LOCK), expiry by the database's clock (CLOCK), one row per dedupe key (CAS).
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.LOCK, Guarantee.CLOCK, Guarantee.CAS})

    def __init__(
        self,
        tx: Transactions,
        owner: str,
        ttl: float,
        build: str = ENGINE_BUILD,
        *,
        team_cap: int | None = None,
        skip_kinds: tuple[str, ...] = (),
        slots: int | None = None,
    ) -> None:
        """`skip_kinds`: kinds this worker cannot run (a chat turn on a worker with no model), left for one that can.
        `slots`: how many rows this owner runs at once, for sharing them between teams; None shares nothing."""
        self.tx, self.owner, self.ttl, self.build, self.team_cap = tx, owner, ttl, build, team_cap
        self.skip_kinds, self.slots = skip_kinds, slots

    async def claim(self) -> Work | None:
        w = engine_work
        async with self.tx.system_tx(CLAIM_WORK) as c:
            now = db_now(c)
            due = sa.or_(
                sa.and_(w.c.status == "queued", w.c.available_at <= now),
                sa.and_(w.c.status == "claimed", w.c.lease_expires_at < now),
            )
            # Read in ix_engine_work_claim's order, so the claim stops at the first row it may take.
            q = (
                cast(sa.Select[Any], sa.select(w.c.id, w.c.tenant_id, _key(w).label("key"), _chat(w).label("chat")))
                .where(due, w.c.build == self.build, w.c.lapses <= MAX_LAPSES)
                .order_by(w.c.priority.desc(), w.c.id)
            )
            if self.skip_kinds:
                q = q.where(w.c.kind.not_in(self.skip_kinds))
            full: list[CapKey] = []
            crowded, batch_first = await self._shares(c, now)
            for _ in range(CAP_TRIES):
                found = None
                for turn in _turns(q, crowded, batch_first):
                    if (found := await self._first(c, turn, now, full)) is not None:
                        break
                if found is None:
                    return None
                if self.team_cap is None:
                    break
                # Two workers can each read the key one under its cap; the second waits here and reads the first's.
                taken: CapKey = (found.tenant_id, found.key, int(found.chat))
                await lock_key(c, f"engine_work_cap:{found.tenant_id}:{found.key}:{taken[2]}")
                held = self._running(now, taken)
                if not any(int(r.n) >= self.team_cap for r in (await c.execute(held)).all()):
                    break
                # That key filled while this claim waited: the next key under its cap is taken instead.
                full.append(taken)
            else:
                return None
            row = (
                await c.execute(
                    w.update()
                    .where(w.c.id == found.id)
                    .values(
                        status="claimed",
                        claimed_by=self.owner,
                        lease_expires_at=now + self.ttl,
                        attempts=w.c.attempts + 1,
                        # Still claimed when taken again: its worker died with the claim, not gave it back.
                        lapses=w.c.lapses + sa.case((w.c.status == "claimed", 1), else_=0),
                    )
                    .returning(*_RETURNED)
                )
            ).one()
        return _work(row)

    async def live(self, key: str) -> int:
        """Chat replies under a live claim for one cap key (a team) in the acting tenant: what a refusal at enqueue
        reads. The team's runs have their own places, so they refuse no reply."""
        async with self.tx.tenant_tx() as c:
            held = self._running(db_now(c), (self.tx.tenant(), key, 1))
            return sum(int(r.n) for r in (await c.execute(held)).all())

    async def open_of(self, run_id: str, kind: str) -> bool:
        """Whether a row of `kind` for `run_id` is still queued or claimed, in any tenant: the v1 sweeper leaves a
        thread to the workers while its chat turn has one."""
        w = engine_work
        q = sa.select(w.c.id).where(w.c.run_id == run_id, w.c.kind == kind, w.c.status.in_(("queued", "claimed")))
        async with self.tx.system_tx(CLAIM_WORK) as c:
            return (await c.execute(q.limit(1))).first() is not None

    async def open_key(self, dedupe_key: str) -> bool:
        """Whether the acting tenant's row under `dedupe_key` is claimed under a lease that has not lapsed: a chat
        reply's process still closing, or a worker that took it over. A queued or lapsed row counts as closed, so an
        install with no worker to take it does not hold the row open for ever. `open_of` does not fit: it reads every
        tenant by run id and counts a queued row, for the sweeper; a retry asks about one key in its own tenant."""
        w = engine_work
        async with self.tx.tenant_tx() as c:
            q = sa.select(w.c.id).where(
                w.c.tenant_id == self.tx.tenant(),
                w.c.dedupe_key == dedupe_key,
                w.c.status == "claimed",
                w.c.lease_expires_at > db_now(c),
            )
            return (await c.execute(q.limit(1))).first() is not None

    async def _shares(self, c: Any, now: Any) -> tuple[list[tuple[str, str]], bool]:
        """How this worker's places are shared now: the keys holding at least half of them, and whether a batch row
        goes before a run because none is running."""
        if self.slots is None:
            return [], False
        w = engine_work
        q = (
            sa.select(
                w.c.tenant_id,
                _key(w).label("key"),
                sa.func.count().label("n"),
                sa.func.sum(sa.case((w.c.priority < RUN_PRIORITY, 1), else_=0)).label("batch"),
            )
            .where(
                w.c.status == "claimed",
                w.c.claimed_by == self.owner,
                w.c.lease_expires_at >= now,
                w.c.build == self.build,
            )
            .group_by(w.c.tenant_id, _key(w))
        )
        held = (await c.execute(q)).all()
        crowded = [(str(r.tenant_id), str(r.key)) for r in held if int(r.n) * 2 >= self.slots]
        return crowded, self.slots >= BATCH_PLACE_FROM and not any(int(r.batch) for r in held)

    async def _first(self, c: Any, q: sa.Select[Any], now: Any, full: list[CapKey]) -> Any:
        """The first row of `q` this claim may take, locked: with a cap, one whose key is under it and not in
        `full`. The first CANDIDATES ids are read without a lock, and only they are locked: SQL Server keeps an
        update lock on every row a locking read touches, so one claim reading every due row would hold them all and a
        second claim (READPAST) would find none."""
        w = engine_work
        if self.team_cap is not None:
            running = self._running(now).subquery("running")
            q = q.select_from(
                w.outerjoin(
                    running,
                    sa.and_(running.c.tenant_id == w.c.tenant_id, running.c.key == _key(w), running.c.chat == _chat(w)),
                )
            ).where(sa.func.coalesce(running.c.n, 0) < self.team_cap)
            for tenant, key, chat in full:
                q = q.where(sa.or_(_not_key(w, tenant, key), _chat(w) != chat))
        for _ in range(CAP_TRIES):
            ids = (await c.execute(q.with_only_columns(w.c.id).limit(CANDIDATES))).scalars().all()
            if not ids:
                return None
            first = q.where(w.c.id.in_(ids)).limit(1)
            if (found := (await c.execute(claim_rows(first, w))).one_or_none()) is not None:
                return found
            # Every candidate was taken, or its key filled, since they were read: read the next ones.
        return None

    def _running(self, now: Any, only: CapKey | None = None) -> sa.Select[Any]:
        """Live claims per tenant and key, replies apart from runs: what the cap counts. A lapsed claim's worker is
        gone, so it is not counted."""
        b = engine_work.alias("busy")
        q = cast(
            sa.Select[Any],
            sa.select(b.c.tenant_id, _key(b).label("key"), _chat(b).label("chat"), sa.func.count().label("n")).where(
                b.c.status == "claimed", b.c.lease_expires_at >= now, b.c.build == self.build
            ),
        )
        if only is not None:
            q = q.where(b.c.tenant_id == only[0], _key(b) == only[1], _chat(b) == only[2])
        return q.group_by(b.c.tenant_id, _key(b), _chat(b))

    async def due(self) -> int:
        """How many rows wait to be claimed now, for the workflow worker's heartbeat."""
        w = engine_work
        async with self.tx.system_tx(CLAIM_WORK) as c:
            now = db_now(c)
            q = (
                sa.select(sa.func.count())
                .select_from(w)
                .where(w.c.status == "queued", w.c.available_at <= now, w.c.build == self.build)
            )
            return int((await c.execute(q)).scalar_one() or 0)

    async def leaving(self, run_id: str, interrupt_id: str, node: str, iteration: int) -> bool:
        """Whether the run's pause is already being left: a decision or callback queued for it, or its time limit due.
        Rows are claimed oldest first, so a reminder queued before the decision is claimed before it."""
        w = engine_work
        async with self.tx.tenant_tx() as c:
            now = db_now(c)
            q = sa.select(w.c.kind, w.c.payload).where(
                w.c.run_id == run_id,
                w.c.status.in_(("queued", "claimed")),
                sa.or_(w.c.kind == "resume", sa.and_(w.c.kind == "timeout", w.c.available_at <= now)),
            )
            rows = (await c.execute(q)).all()
        for r in rows:
            p = cast(Json, r.payload or {})
            if r.kind == "resume" and p.get("interruptId") in (None, interrupt_id):
                return True
            if r.kind == "timeout" and (p.get("node"), p.get("iteration")) == (node, iteration):
                return True
        return False

    async def time_limit(self, run_id: str, waiting: Json) -> TimeLimit | None:
        """The time limit of the pause `waiting` names (node, iteration, interruptId), or None when it has none."""
        w = engine_work
        async with self.tx.tenant_tx() as c:
            q = sa.select(w.c.payload, w.c.available_at, db_now(c).label("now")).where(
                w.c.run_id == run_id, w.c.kind == "timeout", w.c.status.in_(("queued", "claimed", "stuck"))
            )
            found = (await c.execute(q)).all()
        for r in found:
            p = cast(Json, r.payload or {})
            # A review's limit names its interrupt, a timed step's its node and iteration.
            if all(p.get(k) in (None, waiting.get(k)) for k in ("node", "iteration", "interruptId")):
                due = float(cast("float | int", p.get(DUE, r.available_at)))
                return TimeLimit(due, due <= float(r.now))
        return None

    async def answer(self, run_id: str, waiting: Json) -> str | None:
        """The status of an answer to the pause `waiting` names that has not been used: `queued`, `claimed`, or
        `stuck` when the run went Stuck with it; None when there is none. Only an answer queued before the pause's
        time limit fell due counts, and it goes before that limit whichever is claimed first."""
        limit = await self.time_limit(run_id, waiting)
        w = engine_work
        async with self.tx.tenant_tx() as c:
            q = sa.select(w.c.status, w.c.payload).where(
                w.c.run_id == run_id, w.c.kind == "resume", w.c.status.in_(("queued", "claimed", "stuck"))
            )
            found = (await c.execute(q)).all()
        for r in found:
            p = cast(Json, r.payload or {})
            if p.get("interruptId") == waiting.get("interruptId") and not (limit and limit.before(p)):
                return str(r.status)
        return None

    async def late_answers(self, run_id: str, waiting: Json) -> list[tuple[str, Json]]:
        """Each answer to the pause `waiting` names that was queued after its time limit fell due, whatever became
        of its row: its dedupe key and payload. The run still waits there, so none of them was used."""
        limit = await self.time_limit(run_id, waiting)
        if limit is None or not limit.passed:
            return []
        w = engine_work
        async with self.tx.tenant_tx() as c:
            q = sa.select(w.c.dedupe_key, w.c.payload).where(w.c.run_id == run_id, w.c.kind == "resume")
            found = [(str(r.dedupe_key), cast(Json, r.payload or {})) for r in (await c.execute(q)).all()]
        here = waiting.get("interruptId")
        return [(key, p) for key, p in found if p.get("interruptId") == here and limit.before(p)]

    async def renew(self, work: Work) -> bool:
        """Extends this worker's claim; False when it has lapsed and another worker took the row."""
        w = engine_work
        async with self.tx.tenant_tx() as c:
            res = await c.execute(
                w.update()
                .where(w.c.id == work.id, w.c.claimed_by == self.owner, w.c.status == "claimed")
                .values(lease_expires_at=db_now(c) + self.ttl)
            )
            return res.rowcount == 1

    async def done(self, work: Work, *, status: str = "done", error: str | None = None) -> None:
        w = engine_work
        async with self.tx.tenant_tx() as c:
            await c.execute(
                w.update()
                .where(w.c.id == work.id, w.c.claimed_by == self.owner)
                .values(status=status, error=error, lease_expires_at=None)
            )

    async def release(self, work: Work, delay: float, *, error: str | None = None) -> None:
        """Back to the queue after `delay` seconds, the attempt used: it failed and may be tried again."""
        w = engine_work
        async with self.tx.tenant_tx() as c:
            await c.execute(
                w.update()
                .where(w.c.id == work.id, w.c.claimed_by == self.owner)
                .values(status="queued", available_at=db_now(c) + delay, lease_expires_at=None, error=error)
            )

    async def give_back(self, work: Work, delay: float) -> None:
        """Back to the queue after `delay` seconds without using an attempt: nothing failed (the run's lease was busy,
        or this worker is stopping), so the claim's own attempt is returned and no lapse is counted."""
        w = engine_work
        async with self.tx.tenant_tx() as c:
            await c.execute(
                w.update()
                .where(w.c.id == work.id, w.c.claimed_by == self.owner, w.c.status == "claimed")
                .values(
                    status="queued",
                    available_at=db_now(c) + delay,
                    lease_expires_at=None,
                    attempts=sa.case((w.c.attempts > 0, w.c.attempts - 1), else_=0),
                )
            )

    async def enqueue(
        self,
        run_id: str,
        kind: str,
        dedupe_key: str,
        payload: Any = None,
        *,
        after_seconds: float = 0.0,
        team_id: str | None = None,
        claimed: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """Adds a row, or returns the one already written under `dedupe_key`. Returns (row, created). `after_seconds`
        holds the row back until then on the database's clock: a review's deadline. `team_id` names the team of a row
        with no engine run (a chat turn, whose `run_id` is its thread); a run's row reads its run's team. `claimed`
        writes the row already claimed by this owner, so no polling worker can take it between the insert and a
        separate claim (a chat turn, which the process that queued it runs)."""
        w = engine_work
        try:
            async with self.tx.tenant_tx() as c:
                now = db_now(c)
                if kind in ("resume", "timeout"):
                    queued_at = float((await c.execute(sa.select(now))).scalar_one())
                    payload = {**cast(Json, payload or {}), DUE: queued_at + after_seconds}
                held = {"status": "claimed", "claimed_by": self.owner, "lease_expires_at": now + self.ttl}
                await c.execute(
                    w.insert().values(
                        tenant_id=self.tx.tenant(),
                        run_id=run_id,
                        kind=kind,
                        payload=payload,
                        dedupe_key=dedupe_key,
                        **(held if claimed else {"status": "queued"}),
                        build=self.build,
                        available_at=now + after_seconds,
                        attempts=1 if claimed else 0,
                        priority=TURN_PRIORITY if kind == TURN else RUN_PRIORITY,
                        created_at=now_iso(),
                        # The run's team, read in the same statement, so no caller has to name it.
                        team_id=team_id
                        if team_id is not None
                        else sa.select(engine_runs.c.team_id)
                        .where(
                            engine_runs.c.tenant_id == self.tx.tenant(),
                            engine_runs.c.id == run_id,
                            any_team(engine_runs, "a queued row takes its run's team, whoever enqueues it"),
                        )
                        .scalar_subquery(),
                    )
                )
            created = True
        except IntegrityError:
            created = False
        async with self.tx.tenant_tx() as c:
            row = (
                (await c.execute(w.select().where(w.c.tenant_id == self.tx.tenant(), w.c.dedupe_key == dedupe_key)))
                .mappings()
                .one()
            )
        return dict(row), created

    async def withdraw(self, dedupe_key: str) -> None:
        """Takes back a row whose decision was refused after it was written: it turns `refused`, so no reader of
        decisions counts it and no worker claims it. The tenant's role may not delete from this table."""
        w = engine_work
        async with self.tx.tenant_tx() as c:
            await c.execute(
                w.update()
                .where(w.c.tenant_id == self.tx.tenant(), w.c.dedupe_key == dedupe_key)
                .values(kind="refused", status="done", payload=None)
            )


def _turns(q: sa.Select[Any], crowded: list[tuple[str, str]], batch_first: bool) -> list[sa.Select[Any]]:
    """The due rows in the order a claim looks through them. Keys holding half the worker come after every other key's
    rows; within each of the two, a reply goes first, then a batch row when `batch_first`, then the queue's order."""
    w = engine_work
    others = [q.where(*[_not_key(w, tenant, key) for tenant, key in crowded])] if crowded else []
    out: list[sa.Select[Any]] = []
    for rows in (*others, q):
        if batch_first:
            out += [rows.where(w.c.priority > RUN_PRIORITY), rows.where(w.c.priority < RUN_PRIORITY)]
        out.append(rows)
    return out


_RETURNED = (
    engine_work.c.id,
    engine_work.c.tenant_id,
    engine_work.c.run_id,
    engine_work.c.kind,
    engine_work.c.payload,
    engine_work.c.attempts,
    engine_work.c.claimed_by,
    engine_work.c.created_at,
)


def _work(row: Any) -> Work:
    return Work(
        int(row.id),
        row.tenant_id,
        row.run_id,
        row.kind,
        row.payload,
        int(row.attempts),
        row.claimed_by,
        str(row.created_at or ""),
    )


def _key(t: sa.FromClause) -> sa.ColumnElement[str]:
    """The key a row's cap counts: its concurrency key, else its team (agents migration 0125 filled it in on the rows
    queued before it); a row with neither counts under ''. The empty string is literal SQL so the GROUP BY repeats the
    select's expression exactly; a bound value would be a second parameter PostgreSQL does not match."""
    return sa.func.coalesce(t.c.concurrency_key, t.c.team_id, sa.literal_column("''"))


def _chat(t: sa.FromClause) -> sa.ColumnElement[int]:
    """1 for a chat reply's row, 0 for a run's: literal SQL for the reason `_key` gives."""
    one, zero = sa.literal_column("1", sa.Integer), sa.literal_column("0", sa.Integer)
    return sa.case((t.c.kind == sa.literal_column(f"'{TURN}'"), one), else_=zero)


def _not_key(t: sa.FromClause, tenant: str, key: str) -> sa.ColumnElement[bool]:
    return sa.not_(sa.and_(t.c.tenant_id == tenant, _key(t) == key))
