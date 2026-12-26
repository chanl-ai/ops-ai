"""Migration models_0012 moves the call log under the tenant policy, by failure mode: a key's caps lose the spend its
log recorded before the move; a call that named no tenant is lost, or stays in the policed log; a re-run of the
backfill doubles a total; the backfill writes spend nobody reads again (a past day, a run idle past the sweep's
window) or drops a long-running run's earlier calls; the down path loses the tenant-less calls. Seeded with two
tenants' calls and refusals, on each database; the seed and the checks read past the tenant policy, as the migration
does."""

from __future__ import annotations

import asyncio
import importlib.util
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import cast
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from ops_models.store.tables import SPEND_KEPT_IDLE_S
from ops_store.testing import lock_awaited

from .conftest import past_the_call_log_policy

ROOT = Path(__file__).resolve().parents[1]
BEFORE = "models_0011"
MIGRATION = ROOT / "migrations" / "versions" / "0012_call_log_tenant_isolation.py"


async def _sql(url: str, statements: list[tuple[str, dict[str, object]]]) -> list[list[tuple[object, ...]]]:
    engine = create_async_engine(url)
    out: list[list[tuple[object, ...]]] = []
    async with engine.begin() as c, past_the_call_log_policy(c):
        for text, params in statements:
            result = await c.execute(sa.text(text), params)
            out.append([tuple(r) for r in result.all()] if result.returns_rows else [])
    await engine.dispose()
    return out


INSERT = (
    "INSERT INTO model_call_log (id, key_id, alias, input_tokens, output_tokens, cost, latency_ms, outcome, run_id, "
    "tenant_id, created_at, images) "
    "VALUES (:id, :k, 'bank-standard', 1, 1, :cost, 1, :outcome, :run, :tenant, :at, 0)"
)


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("models_0012", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def module_kept_idle() -> float | None:
    return cast(float | None, getattr(_migration(), "KEPT_IDLE_S", None))


async def _rerun(url: str, statements: list[str]) -> None:
    await _sql(url, [(text, {}) for text in statements])


async def _move_one_at_a_time(url: str, source: str, target: str, which: str) -> None:
    engine = create_async_engine(url)
    move = _migration().move_batches
    async with engine.begin() as c, past_the_call_log_policy(c):
        await c.run_sync(lambda s: move(s, source, target, which, batch=1))
    await engine.dispose()


def test_the_log_moves_under_the_policy_with_its_spend_and_its_refusals_kept(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The chain's env reads the URL from Settings, so Alembic migrates the database this case runs on.
    monkeypatch.setenv("OPS_DATABASE_URL", database_url)
    dialect = make_url(database_url).get_backend_name()
    cfg = Config(str(ROOT / "alembic.ini"))
    key = f"workflow:mig-{uuid4().hex[:8]}"
    now = datetime.now(UTC)
    idle = now - timedelta(seconds=SPEND_KEPT_IDLE_S + 86400)
    seeded = [
        ("t_a", "ok", "0.25", "run_m1", now),
        ("t_b", "ok", "0.50", "run_m1", now),
        ("t_b", "ok", "1.00", None, now),
        (None, "denied", "0", "run_m1", now),
        (None, "denied", "0", None, now),
        # A run that started before the window and is still going keeps its whole total.
        ("t_a", "ok", "0.30", "run_long", idle),
        ("t_a", "ok", "0.10", "run_long", now),
        # A run idle past the window, and a past day, are spend no cap reads again.
        ("t_a", "ok", "0.05", "run_gone", idle),
        ("t_b", "ok", "0.07", None, now - timedelta(days=1)),
    ]
    ids = [f"mc_mig_{uuid4().hex[:10]}" for _ in seeded]
    command.downgrade(cfg, BEFORE)
    try:
        rows: list[tuple[str, dict[str, object]]] = [
            (INSERT, {"id": i, "k": key, "tenant": t, "outcome": o, "cost": Decimal(c), "run": r, "at": at})
            for i, (t, o, c, r, at) in zip(ids, seeded, strict=True)
        ]
        asyncio.run(_sql(database_url, rows))
        command.upgrade(cfg, "head")
        spend_q = (
            "SELECT period, amount, calls, last_call_s FROM model_key_spend "
            "WHERE key_id = :k AND period NOT LIKE 'sec:%' ORDER BY period"
        )
        log_q = "SELECT id FROM model_call_log WHERE key_id = :k AND tenant_id IS NULL"
        kept_q = "SELECT count(*) FROM model_calls_untenanted WHERE key_id = :k"
        day = f"day:{now.date().isoformat()}"
        spend, nulls, kept = asyncio.run(
            _sql(database_url, [(spend_q, {"k": key}), (log_q, {"k": key}), (kept_q, {"k": key})])
        )
        assert [r[:3] for r in spend] == [
            (day, Decimal("1.85"), 6),
            ("run:run_long", Decimal("0.40"), 2),
            ("run:run_m1", Decimal("0.75"), 3),
        ], "the caps lost logged spend, or the backfill wrote spend no cap reads"
        assert all(abs(cast(float, r[3]) - now.timestamp()) < 60 for r in spend), (
            "a row's last call is not its newest call"
        )
        assert module_kept_idle() == SPEND_KEPT_IDLE_S, "the backfill and the sweep keep different windows"
        assert (nulls, kept) == ([], [(2,)]), "a tenant-less call stayed in the policed log or was lost"

        # The backfill sets totals from the log, so a second run changes nothing.
        asyncio.run(_rerun(database_url, _migration().backfill_sql(dialect)))
        assert asyncio.run(_sql(database_url, [(spend_q, {"k": key})]))[0] == spend, "a re-run changed a total"

        # The move goes a batch at a time: one row per batch still moves both calls each way, none lost or left.
        legs = [("model_calls_untenanted", "model_call_log", "1 = 1", 2, 0)]
        legs.append(("model_call_log", "model_calls_untenanted", "tenant_id IS NULL", 0, 2))
        for source, target, which, in_log, in_untenanted in legs:
            asyncio.run(_move_one_at_a_time(database_url, source, target, which))
            nulls, kept = asyncio.run(_sql(database_url, [(log_q, {"k": key}), (kept_q, {"k": key})]))
            assert (len(nulls), kept) == (in_log, [(in_untenanted,)]), f"a batched move to {target} lost or left a call"

        command.downgrade(cfg, BEFORE)
        back = "SELECT count(*) FROM model_call_log WHERE key_id = :k AND tenant_id IS NULL"
        tables = (
            # Upper case: SQL Server's binary collation matches catalog names exactly; PostgreSQL folds them.
            "SELECT count(*) FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_NAME IN ('model_key_spend', 'model_calls_untenanted')"
        )
        restored, gone = asyncio.run(_sql(database_url, [(back, {"k": key}), (tables, {})]))
        assert (restored, gone) == ([(2,)], [(0,)]), "the down path lost the tenant-less calls or left a table"
    finally:
        command.upgrade(cfg, "head")
        asyncio.run(_sql(database_url, [("DELETE FROM model_call_log WHERE key_id = :k", {"k": key})]))


def test_a_call_an_old_pod_is_writing_during_the_move_still_counts_toward_the_cap(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backfill totals a key's spend from the log: a call inserted, not yet committed, when the migration starts
    is counted, because the migration waits for the log's writers before it reads."""
    monkeypatch.setenv("OPS_DATABASE_URL", database_url)
    cfg = Config(str(ROOT / "alembic.ini"))
    key, now = f"workflow:lock-{uuid4().hex[:8]}", datetime.now(UTC)
    row = {"id": f"mc_lk_{uuid4().hex[:10]}", "k": key, "tenant": "t_a", "outcome": "ok", "run": None, "at": now}

    async def race() -> None:
        engine = create_async_engine(database_url)
        async with engine.connect() as c:
            await c.begin()
            async with past_the_call_log_policy(c):
                await c.execute(sa.text(INSERT), {**row, "cost": Decimal("0.40")})
            migrating = asyncio.ensure_future(asyncio.to_thread(command.upgrade, cfg, "head"))
            if engine.dialect.name == "postgresql":
                # The commit comes only once the migration waits for the log's lock, however long it took to get there.
                await lock_awaited(engine, "model_call_log", by=migrating)
            else:
                await asyncio.sleep(1.0)  # SQL Server: time for the migration to start and reach the log
            await c.commit()
            await asyncio.wait_for(migrating, 60)
        await engine.dispose()

    command.downgrade(cfg, BEFORE)
    try:
        asyncio.run(race())
        q = "SELECT amount FROM model_key_spend WHERE key_id = :k AND period LIKE 'day:%'"
        assert asyncio.run(_sql(database_url, [(q, {"k": key})]))[0] == [(Decimal("0.4"),)], "the call was missed"
    finally:
        command.upgrade(cfg, "head")
        asyncio.run(_sql(database_url, [("DELETE FROM model_call_log WHERE key_id = :k", {"k": key})]))


ALIAS_OUTCOME = {"ix_model_call_log_alias": "alias", "ix_model_call_log_outcome": "outcome"}


async def _alias_outcome_indexes(url: str, *, drop: bool = False) -> set[str]:
    """The log's alias and outcome indexes that exist, after dropping them first when asked."""
    log = sa.Table("model_call_log", sa.MetaData(), *(sa.Column(c, sa.String(64)) for c in ALIAS_OUTCOME.values()))
    engine = create_async_engine(url)
    async with engine.begin() as c:
        if drop:
            for name, column in ALIAS_OUTCOME.items():
                await c.run_sync(sa.Index(name, log.c[column]).drop, checkfirst=True)
        found = await c.run_sync(lambda s: {str(i["name"]) for i in sa.inspect(s).get_indexes("model_call_log")})
    await engine.dispose()
    return found & set(ALIAS_OUTCOME)


def test_a_log_migrated_before_its_alias_and_outcome_indexes_gets_them_and_goes_down(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database that ran models_0012 before it indexed alias and outcome gets both from the next revision, a re-run
    keeps them, and the way down past models_0012 does not fail on an index that is not there."""
    monkeypatch.setenv("OPS_DATABASE_URL", database_url)
    cfg = Config(str(ROOT / "alembic.ini"))
    command.downgrade(cfg, "models_0012")
    try:
        assert asyncio.run(_alias_outcome_indexes(database_url, drop=True)) == set()
        command.upgrade(cfg, "head")
        assert asyncio.run(_alias_outcome_indexes(database_url)) == set(ALIAS_OUTCOME)
        command.downgrade(cfg, "models_0012")
        command.upgrade(cfg, "head")
        assert asyncio.run(_alias_outcome_indexes(database_url)) == set(ALIAS_OUTCOME)
        asyncio.run(_alias_outcome_indexes(database_url, drop=True))
        command.downgrade(cfg, BEFORE)
        assert asyncio.run(_alias_outcome_indexes(database_url)) == set()
    finally:
        command.upgrade(cfg, "head")
