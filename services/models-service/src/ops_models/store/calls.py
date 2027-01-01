"""The model call log: one row per authenticated completion, a denial included, holding metadata and never a prompt
or a completion, plus one `retried` row per provider attempt that failed and was retried, linked to its call by
`attempt_of` and left out of the list and its counts. A call that names a tenant is that tenant's row; one that names
none, refused or served, is a row of model_calls_untenanted. Either way the key's spend per period moves in the same
transaction (`CallLog.record` opens one when no request has), which is what its caps read."""

from __future__ import annotations

import asyncio
import hashlib
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import ClassVar, NotRequired, TypedDict

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_service_kit.http import ListResult, Out
from ops_service_kit.listing import ListParams
from ops_store import Guarantee, background, isolation
from ops_store.dialect import insert_ignore
from ops_store.listing import list_page
from ops_store.rows import rows
from ops_store.search import contains
from ops_store.store import Store

from .provider_keys import ROLE
from .tables import SPEND_KEPT_IDLE_S
from .tables import model_call_log as t
from .tables import model_calls_untenanted as untenanted_calls
from .tables import model_key_spend as spend
from .tables import model_keys as keys_table

# Why a key's spend and the calls that name no tenant are read and written with no tenant (`Store.install_tx`): a
# key's caps sum what it spent for every tenant, and a call that names no tenant has none to be held to.
KEY_SPEND = "model_key_spend"


# The sweep of a key's day and run spend once idle for SPEND_KEPT_IDLE_S (its `sec:` rows go sooner, in `record`).
SPEND_SWEEP = background.register(
    background.retention(spend, spend.c.last_call_s, SPEND_KEPT_IDLE_S, key="models_spend_retention", service="models")
).key

# How long a call's hold on its key's caps is trusted: a hold older than this belongs to a process that died between
# the gate and the settle, and the next call's admission deletes it. Longer than any provider timeout.
HOLD_TTL = timedelta(minutes=10)

# The spend row a gate writes to take its key's admission lock (`KeySpend.hold`); it holds no amount.
HOLD_LOCK = "holdlock"

# The rate limit's window, and how long a second's count is kept past it.
RATE_WINDOW = timedelta(seconds=60)
KEPT = timedelta(seconds=120)


class CallLogRow(TypedDict):
    """One call's row in the call log (`store.tables._call_columns`, with its tenant and images)."""

    id: str
    key_id: str
    alias: str
    sensitivity: str | None
    tenant_id: str | None
    # Each sent only by the caller that has it (a chat call's thread, an embedding's none).
    run_id: NotRequired[str | None]
    step_id: NotRequired[str | None]
    thread_id: NotRequired[str | None]
    request_hash: NotRequired[str | None]
    images: int
    input_tokens: int
    output_tokens: int
    cost: Decimal
    latency_ms: int
    outcome: str
    reason: str | None
    # Unset on a call refused before an alias version was chosen.
    alias_version: NotRequired[int | None]
    provider_model: NotRequired[str | None]
    # Set when the install's shared default served the call; a tenant's row only.
    served_by_shared: NotRequired[bool]
    # Set only by a replay or a test that places a call in the past; the table defaults it to now.
    created_at: NotRequired[datetime]
    # Set only on a provider attempt that failed and was retried: its call's own row id.
    attempt_of: NotRequired[str | None]
    # The parts of input_tokens read from the provider's prompt cache and written to it; the table defaults each to 0.
    cached_input_tokens: NotRequired[int]
    cache_write_tokens: NotRequired[int]


class CallRow(Out):
    """One call as the list shows it: metadata, never a prompt or a completion."""

    id: str
    key_id: str
    alias: str
    alias_version: int | None
    provider_model: str | None
    input_tokens: int
    output_tokens: int
    cost: Decimal
    latency_ms: int
    outcome: str
    reason: str | None
    run_id: str | None
    step_id: str | None
    thread_id: str | None
    request_hash: str | None
    created_at: datetime
    images: int
    served_by_shared: bool
    cached_input_tokens: int
    cache_write_tokens: int


class KeyTotal(Out):
    """One key's matching calls and their cost."""

    key_id: str
    calls: int
    cost: Decimal


class RunTotal(Out):
    """One run's matching calls summed; `run_id` is None for the calls that named no run."""

    run_id: str | None
    calls: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    cost: Decimal


class CallList(ListResult[CallRow]):
    """A page of calls, and per key every matching call's count and cost: a sum over the list, which facets (counts
    per value) cannot hold. `by_run` sums the same calls per run when the list names a thread, and is None otherwise:
    a tenant's whole log has no bound on its runs."""

    by_key: list[KeyTotal]
    by_run: list[RunTotal] | None = None


LISTED = (
    t.c.id,
    t.c.key_id,
    t.c.alias,
    t.c.alias_version,
    t.c.provider_model,
    t.c.input_tokens,
    t.c.output_tokens,
    t.c.cost,
    t.c.latency_ms,
    t.c.outcome,
    t.c.reason,
    t.c.run_id,
    t.c.step_id,
    t.c.thread_id,
    t.c.request_hash,
    t.c.created_at,
    t.c.images,
    t.c.served_by_shared,
    t.c.cached_input_tokens,
    t.c.cache_write_tokens,
)


def _tag(value: str) -> str:
    """A short fixed-width stand-in for an id, so a hold's period fits the column whatever the run or tenant id."""
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def hold_periods(call_id: str, *, run_id: str | None, tenant_id: str | None) -> list[str]:
    """The rows one call's hold is kept in: for the key, and for its run and its tenant's share when it has them."""
    call = _tag(call_id)
    periods = [f"hold:k:{call}"]
    if run_id:
        periods.append(f"hold:r:{_tag(run_id)}:{call}")
    if tenant_id:
        periods.append(f"hold:t:{_tag(tenant_id)}:{call}")
    return periods


class CapTotals(Out):
    """What a key's caps read: its spend today and on one run, and its calls in the last minute."""

    today: Decimal
    run: Decimal
    recent: int


def _second(now: datetime) -> datetime:
    return now.replace(microsecond=0)


class KeySpend(Store):
    """Per key and period, what it spent and how many calls it made, across every tenant; and the calls that named no
    tenant. Install tables, run as the service's own login."""

    # Spend is added in the database (amount = amount + n), so concurrent calls never lose one another's count, and it
    # moves in the transaction of the call's row (CAS, TRANSACTION).
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.CAS, Guarantee.TRANSACTION})

    async def totals(self, key_id: str, now: datetime, *, run_id: str | None = None) -> CapTotals:
        """The key's spend since `now`'s UTC midnight and on `run_id`, and its calls in the seconds that overlap the
        last minute (a second counts while any part of it is inside the window)."""
        day, run = f"day:{now.date().isoformat()}", f"run:{run_id}" if run_id else None
        rate = sa.and_(spend.c.period.like("sec:%"), spend.c.starts_at > now - RATE_WINDOW - timedelta(seconds=1))
        periods = [p for p in (day, run) if p]
        q = sa.select(spend.c.period, spend.c.amount, spend.c.calls).where(
            spend.c.key_id == key_id, sa.or_(spend.c.period.in_(periods), rate)
        )
        async with self.install_tx(KEY_SPEND, tables=(spend,)) as c:
            found = (await c.execute(q)).all()
        amounts = {p: Decimal(str(a)) for p, a, _ in found}
        recent = sum(int(n) for p, _, n in found if p.startswith("sec:"))
        return CapTotals(
            today=amounts.get(day, Decimal(0)), run=amounts.get(run, Decimal(0)) if run else Decimal(0), recent=recent
        )

    async def record(
        self,
        key_id: str,
        cost: Decimal,
        run_id: str | None,
        now: datetime,
        *,
        untenanted: sa.Executable | None,
        once: bool = False,
        rated: bool = True,
    ) -> bool:
        """Adds one call to its key's second, day and run, and writes the call's row here (`untenanted`) when it named
        no tenant. With `once` (a replay's row, written if its id is not), False and nothing added when it was not.
        A call not `rated` (a replayed answer, which reached no provider) skips the second the rate limit counts."""
        second = _second(now)
        periods = {f"day:{now.date().isoformat()}": second}
        if rated:
            periods[f"sec:{int(second.timestamp())}"] = second
        if run_id:
            periods[f"run:{run_id}"] = second
        async with self.install_tx(KEY_SPEND, tables=(untenanted_calls, spend)) as c:
            if untenanted is not None:
                written = (await c.execute(untenanted)).rowcount
                if once and not written:
                    return False
            for period, starts_at in periods.items():
                await _add(c, key_id, period, starts_at, cost, at_s=now.timestamp())
            stale = sa.and_(spend.c.key_id == key_id, spend.c.period.like("sec:%"), spend.c.starts_at < now - KEPT)
            await c.execute(spend.delete().where(stale))
        return True

    async def hold(
        self,
        key_id: str,
        call_id: str,
        amount: Decimal,
        now: datetime,
        *,
        run_id: str | None,
        tenant_id: str | None,
        run_cap: Decimal | None,
    ) -> tuple[str, str] | None:
        """Holds the most the call can cost against the key's budget, daily cap and run cap, or returns the refusal
        (code, message) when spent plus held plus this hold would pass one. A sentinel row of the key's spend is written
        first and keeps its lock to the end of the transaction, so two calls that each fit alone cannot both be admitted
        past a cap, and a writer of the key's own row (a settle, a rotation) is never made to wait on a gate. The holds
        are read before the key's spent total: a settle that lands between the reads adds its spend and frees its hold
        in one transaction, so the call is counted twice and refused, never missed. Holds older than HOLD_TTL belong
        to a process that died before settling and are deleted here."""
        day, run = f"day:{now.date().isoformat()}", f"run:{run_id}" if run_id else None
        async with self.install_tx(KEY_SPEND, tables=(spend, keys_table)) as c:
            await _add(c, key_id, HOLD_LOCK, now, Decimal(0), at_s=now.timestamp())
            await c.execute(
                spend.delete().where(
                    spend.c.key_id == key_id, spend.c.period.like("hold:%"), spend.c.starts_at < now - HOLD_TTL
                )
            )
            wanted = [spend.c.period.like("hold:k:%"), spend.c.period.in_([day, run] if run else [day])]
            if run_id:
                wanted.append(spend.c.period.like(f"hold:r:{_tag(run_id)}:%"))
            rows = (
                await c.execute(
                    sa.select(spend.c.period, spend.c.amount).where(spend.c.key_id == key_id, sa.or_(*wanted))
                )
            ).all()
            held = {p: Decimal(str(a)) for p, a in rows}
            key = (await c.execute(sa.select(keys_table).where(keys_table.c.id == key_id))).first()
            if key is None:
                return None
            key_held = sum((a for p, a in held.items() if p.startswith("hold:k:")), Decimal(0))
            run_held = sum((a for p, a in held.items() if p.startswith("hold:r:")), Decimal(0))
            if Decimal(str(key.spent)) + key_held + amount > Decimal(str(key.budget)):
                return (
                    "key_budget_exhausted",
                    f"Model key {key_id} has {key.budget} of budget and this call could pass it.",
                )
            if key.daily_cap is not None and held.get(day, Decimal(0)) + key_held + amount > Decimal(
                str(key.daily_cap)
            ):
                return "daily_spend_cap", f"Model key {key_id} could pass its {key.daily_cap} for today with this call."
            if run is not None and run_cap is not None and held.get(run, Decimal(0)) + run_held + amount > run_cap:
                return "run_spend_cap", f"Run {run_id} could pass its {run_cap} on model key {key_id} with this call."
            for period in hold_periods(call_id, run_id=run_id, tenant_id=tenant_id):
                await c.execute(
                    spend.insert().values(
                        key_id=key_id, period=period, amount=amount, calls=0, starts_at=now, last_call_s=now.timestamp()
                    )
                )
        return None

    async def held_for_tenant(self, key_id: str, tenant_id: str) -> Decimal:
        """What calls in flight hold against the tenant's share of a per-tenant key."""
        async with self.install_tx(KEY_SPEND, tables=(spend,)) as c:
            q = sa.select(spend.c.amount).where(
                spend.c.key_id == key_id, spend.c.period.like(f"hold:t:{_tag(tenant_id)}:%")
            )
            return sum((Decimal(str(a)) for (a,) in (await c.execute(q)).all()), Decimal(0))

    async def release(self, key_id: str, call_id: str, *, run_id: str | None, tenant_id: str | None) -> None:
        """Deletes the call's hold; in the settle's transaction when one is open, so the spend and the release land
        together."""
        periods = hold_periods(call_id, run_id=run_id, tenant_id=tenant_id)
        async with self.install_tx(KEY_SPEND, tables=(spend,)) as c:
            await c.execute(spend.delete().where(spend.c.key_id == key_id, spend.c.period.in_(periods)))

    def sweep_tx(self) -> AbstractAsyncContextManager[AsyncConnection]:
        """The transaction one pass of the spend sweep deletes in: install-wide, as the rows are every tenant's."""
        return self.install_tx(KEY_SPEND, tables=(spend,))

    async def keep_sweeping(self, stop: asyncio.Event, *, every_s: float | None = None) -> None:
        """The listed spend sweep, one pass an hour (or every `every_s`), reported on /health/background."""

        def tx() -> AbstractAsyncContextManager[AsyncConnection]:
            # Looked up on each pass, so a pass reaches the store as it is then.
            return self.sweep_tx()

        await background.run_sweep(SPEND_SWEEP, tx, stop=stop, every_s=every_s)


async def _written(store: Store, c: AsyncConnection, row: sa.Insert, *, once: bool) -> bool:
    """Writes a tenant's call row; with `once`, in a savepoint, and False when its id is already written (a replay of
    a call charged before), the request's transaction left usable."""
    if not once:
        await c.execute(row)
        return True
    try:
        async with store.attempt(c):
            await c.execute(row)
    except IntegrityError:
        return False
    return True


async def _add(
    c: AsyncConnection, key_id: str, period: str, starts_at: datetime, amount: Decimal, *, at_s: float
) -> None:
    """Adds in the database (amount = amount + n), so concurrent calls never lose one another's spend: an update,
    then an insert of the first row, then the update again when a concurrent call inserted it first."""
    where = (spend.c.key_id == key_id, spend.c.period == period)
    bump = (
        spend.update()
        .where(*where)
        .values(
            amount=spend.c.amount + amount,
            calls=spend.c.calls + 1,
            last_call_s=sa.case((spend.c.last_call_s < at_s, at_s), else_=spend.c.last_call_s),
        )
    )
    if (await c.execute(bump)).rowcount:
        return
    first = {
        "key_id": key_id,
        "period": period,
        "amount": amount,
        "calls": 1,
        "starts_at": starts_at,
        "last_call_s": at_s,
    }
    if not (await c.execute(insert_ignore(c, spend, first, keys=["key_id", "period"]))).rowcount:
        await c.execute(bump)


class CallLog(Store):
    """The tenant's own calls, run as ROLE in that tenant so the database holds each row to it; the key's spend moves
    with each row (`KeySpend`)."""

    role = ROLE

    def __init__(self, engine: AsyncEngine) -> None:
        super().__init__(engine)
        self.spend = KeySpend(engine)

    async def record(self, row: CallLogRow, *, at: datetime | None = None, once: bool = False) -> bool:
        """Writes the call's row, in the current tenant's log when it names a tenant, and its key's spend, in one
        transaction: the request's when one is open, else one of its own, so a row never commits without its spend.
        A replay passes `at`, when the provider answered, so the spend lands in that call's day, and `once`: False,
        and nothing written, when the call's id already has its row. A replayed answer and a retried attempt (part of
        one call) are left out of the key's rate limit."""
        now = at or datetime.now(UTC)
        untenanted = None
        cost, run_id = Decimal(str(row.get("cost") or 0)), row.get("run_id")
        async with isolation.request_transaction():
            if row.get("tenant_id"):
                async with self.tx() as c:
                    if not await _written(self, c, t.insert().values(**row), once=once):
                        return False
            else:
                # A call that named no tenant never reaches the shared default.
                values = {k: v for k, v in row.items() if k not in ("tenant_id", "served_by_shared")}
                # A replay's row skips an id already written: an install-wide block takes no savepoint.
                untenanted = (
                    insert_ignore(self.engine, untenanted_calls, values, keys=["id"])
                    if once
                    else untenanted_calls.insert().values(**values)
                )
            run = str(run_id) if run_id else None
            rated = row.get("outcome") not in ("replayed", "retried")
            return await self.spend.record(
                str(row["key_id"]), cost, run, now, untenanted=untenanted, once=once, rated=rated
            )

    async def totals(self, key_id: str, now: datetime, *, run_id: str | None = None) -> CapTotals:
        return await self.spend.totals(key_id, now, run_id=run_id)

    async def page(
        self,
        params: ListParams,
        *,
        key_id: str | None = None,
        alias: str | None = None,
        outcome: str | None = None,
        thread_id: str | None = None,
    ) -> CallList:
        """One page of the tenant's matching calls on the shared list contract, newest first, and per key the number
        of all matching calls and their cost, read in one transaction so the totals count the rows the page counts.
        `search` matches the key, the alias or the outcome; `ids` names exact rows whatever the search says."""
        given = {"key_id": key_id, "alias": alias, "outcome": outcome, "thread_id": thread_id}
        # A retried attempt is part of its call, which is listed and counted once.
        where = [t.c.attempt_of.is_(None), *(t.c[name] == value for name, value in given.items() if value)]
        words = (params.search or "").strip()
        if params.ids is not None:
            where.append(t.c.id.in_(params.ids))
        elif words:
            # Here rather than list_page's `search`, so the key totals count the same rows as the page.
            where.append(sa.or_(*(contains(c, words) for c in (t.c.key_id, t.c.alias, t.c.outcome))))
        totals = (
            sa.select(
                t.c.key_id,
                sa.func.count(t.c.id).label("calls"),
                sa.func.coalesce(sa.func.sum(t.c.cost), 0).label("cost"),
            )
            .where(*where)
            .group_by(t.c.key_id)
        )
        # Summed as 64-bit numbers: SQL Server sums an INTEGER column as INTEGER and fails past 2,147,483,647.
        tokens = ("input_tokens", "cached_input_tokens", "output_tokens")
        run_totals = (
            sa.select(
                t.c.run_id,
                sa.func.count(t.c.id).label("calls"),
                *(sa.func.coalesce(sa.func.sum(sa.cast(t.c[n], sa.BigInteger)), 0).label(n) for n in tokens),
                sa.func.coalesce(sa.func.sum(t.c.cost), 0).label("cost"),
            )
            .where(*where)
            .group_by(t.c.run_id)
        )
        query = sa.select(*LISTED).where(*where)
        async with self.tx() as c:
            page = await list_page(
                c,
                query,
                params,
                sortable={"createdAt": t.c.created_at},
                default_sort=t.c.created_at.desc(),
            )
            by_key = await rows(c, totals, KeyTotal)
            by_run = await rows(c, run_totals, RunTotal) if thread_id else None
        return CallList.model_validate({**page, "by_key": by_key, "by_run": by_run})
