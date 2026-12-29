"""Revision 0034 copies each workspace's certificates, group rules and grants out of the provider's config and the audit
log. By failure mode: two workspaces that gave a provider the same id lose rows or share them; a grant names a provider
its workspace does not have; the step run again after it finished, after it was undone, or over a database that already
holds part of its tables or rows ends elsewhere than one whole run. The test builds that part itself: PostgreSQL runs
the upgrade in one transaction, so a stop there leaves nothing behind. Runs the real chain: down to 0033, rows as that
revision held them, up to 0034, then the rows removed and back to head. Synchronous: Alembic's environment runs its
own event loop."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import create_async_engine

from ops_service_kit.ids import new_id, now_iso
from ops_signin.fake_idp import self_signed

from .conftest import alembic_config, seed_tx

BEFORE, STEP = "0033_agent_changes_approvals", "0034_saml_sign_in"
# Ids a workspace's admin chooses: both workspaces have a COMPANY, and the two ids end in the same 20 characters.
COMPANY, PARTNER = "company-single-sign-on-service", "partner-single-sign-on-service"
MADE = ("signin_break_glass", "signin_grants", "signin_group_rules", "signin_certificates")
SEEDED = ("audit_entries", "members", "signin_providers", "users", "teams", "tenants")
JSONS = ("allowed_domains", "owner_groups", "config", "detail")
Rows = dict[str, list[tuple[Any, ...]]]


def _table(name: str, *columns: str) -> sa.TableClause:
    return sa.table(name, *(sa.column(c, sa.JSON() if c in JSONS else sa.String()) for c in columns))


def _on(url: str, tenant: str, work: Callable[[sa.Connection], Any]) -> Any:
    async def run() -> Any:
        engine = create_async_engine(url)
        try:
            async with seed_tx(engine, tenant) as c:
                return await c.run_sync(work)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _workspace(t: str, *, partner: bool) -> tuple[list[tuple[str, dict[str, Any]]], Rows]:
    """A workspace's rows as 0033 held them, and what the step must leave it. A guest came through PARTNER, which only
    the workspace with `partner` still has."""
    now, pem, desk, audit = now_iso(), self_signed(t)[1], f"{t}_desk", f"{t}_audit"
    loans = {"group": "Loan officers", "team": desk, "role": "builder"}
    checks = {"group": "Auditors", "team": audit, "role": "viewer"}
    providers = [(COMPANY, "saml", {"certificate": pem, "groups": {"source": "groups", "map": [loans, checks]}})]
    if partner:
        providers.append((PARTNER, "oidc", {"groups": {"source": "groups", "map": [loans]}}))
    own: dict[str, Any] = {"tenant_id": t, "created_at": now}
    seeds: list[tuple[str, dict[str, Any]]] = [
        ("tenants", {"id": t, "name": t, "status": "active", "allowed_domains": [], "created_at": now})
    ]
    nobody: list[str] = []
    for team in (desk, audit):
        named: dict[str, Any] = {"id": team, "name": team, "name_key": team, "status": "active"}
        seeds.append(("teams", named | {"owner_groups": nobody, "scope": "owned"} | own))
    for provider, kind, config in providers:
        row = {"id": provider, "kind": kind, "label": kind, "enabled": sa.true(), "config": config, "updated_at": now}
        seeds.append(("signin_providers", row | own))
    for why, role, provider in (("jit", "viewer", COMPANY), ("group", "builder", COMPANY), ("jit", "viewer", PARTNER)):
        m = f"{t}_{why}_{provider[:7]}"
        person = {"id": m, "email": f"{m}@bank.test", "status": "active"} | own
        entry = {"id": new_id("aud"), "tenant_id": t, "team_id": desk, "actor": m, "action": f"member.{why}", "at": now}
        entry |= {"target_kind": "member", "target_id": m, "request_id": "r", "detail": {"provider": provider}}
        seeds += [
            ("users", person | {"name": m}),
            ("members", person | {"team_id": desk, "user_id": m, "role": role, "updated_at": now}),
            ("audit_entries", entry),
        ]
    rules = [(COMPANY, "Auditors", audit, "viewer"), (COMPANY, "Loan officers", desk, "builder")]
    # Each grant, then the rule it names with that rule's own workspace and provider.
    grants = [
        (f"{t}_group_company", COMPANY, "group", t, COMPANY, "Loan officers"),
        (f"{t}_jit_company", COMPANY, "jit", None, None, None),
    ]
    if partner:
        rules.append((PARTNER, "Loan officers", desk, "builder"))
        grants.append((f"{t}_jit_partner", PARTNER, "jit", None, None, None))
    return seeds, {"certificates": [(COMPANY, pem)], "rules": rules, "grants": grants}


def _seed(c: sa.Connection, seeds: list[tuple[str, dict[str, Any]]]) -> None:
    for name, row in seeds:
        c.execute(_table(name, *row).insert().values(**row))


def _held(c: sa.Connection, t: str) -> Rows:
    asked = {
        "certificates": "SELECT provider_id, pem FROM signin_certificates WHERE tenant_id = :t ORDER BY 1, 2",
        "rules": "SELECT provider_id, group_value, team_id, role FROM signin_group_rules WHERE tenant_id = :t "
        "ORDER BY 1, 2",
        "grants": "SELECT g.member_id, g.provider_id, g.why, r.tenant_id, r.provider_id, r.group_value "
        "FROM signin_grants g LEFT JOIN signin_group_rules r ON r.id = g.rule_id WHERE g.tenant_id = :t ORDER BY 1, 2",
    }
    return {k: [tuple(r) for r in c.execute(sa.text(sql), {"t": t})] for k, sql in asked.items()}


def _made(c: sa.Connection) -> dict[str, list[Any]]:
    """The step's columns and indexes and, on PostgreSQL, its row policies and look-up functions."""
    look, out = sa.inspect(c), dict[str, list[Any]]()
    for t in (*MADE, "signin_providers", "signin_flows"):
        out[t] = sorted([k["name"] for k in look.get_columns(t)] + [str(i["name"]) for i in look.get_indexes(t)])
    if c.dialect.name == "postgresql":
        policies = "SELECT tablename, policyname FROM pg_policies WHERE tablename LIKE 'signin%' ORDER BY 1, 2"
        functions = "SELECT proname FROM pg_proc WHERE proname LIKE 'platform_signin%' ORDER BY 1"
        out |= {q: [tuple(r) for r in c.execute(sa.text(q))] for q in (policies, functions)}
    return out


def _drop(c: sa.Connection, *parts: str) -> None:
    """Takes away the named tables and columns of the step, where they are there."""
    op, look = Operations(MigrationContext.configure(c)), sa.inspect(c)
    if c.dialect.name == "postgresql":
        for signature in ("platform_signin_sp(text)", "platform_signin_watch()"):
            c.execute(sa.text(f"DROP FUNCTION IF EXISTS {signature}"))
    for table in (t for t in MADE if t in parts and look.has_table(t)):
        op.drop_table(table)
    for table, column in (("signin_providers", "sp_id"), ("signin_flows", "test_result")):
        if column in parts and column in {k["name"] for k in look.get_columns(table)}:
            if any(i["name"] == f"ux_{table}_{column}" for i in look.get_indexes(table)):
                op.drop_index(f"ux_{table}_{column}", table_name=table)
            op.drop_column(table, column)


def _stop(c: sa.Connection, t: str, seeds: list[tuple[str, dict[str, Any]]], stopped: str) -> None:
    """A database that holds part of the step: the certificates' table alone, or every table with one workspace copied
    and one rule of this one, whose providers' maps are still in place."""
    if stopped == "tables":
        _drop(c, *MADE[:3], "test_result")
        c.execute(sa.text("DELETE FROM signin_certificates"))
    else:
        _drop(c)
        c.execute(sa.text("DELETE FROM signin_grants"))
        c.execute(sa.text("DELETE FROM signin_group_rules WHERE tenant_id = :t AND group_value = 'Auditors'"), {"t": t})
    p = _table("signin_providers", "id", "tenant_id", "config")
    for row in (r for name, r in seeds if name == "signin_providers"):
        c.execute(p.update().where(p.c.tenant_id == t, p.c.id == row["id"]).values(config=row["config"]))


@pytest.mark.parametrize("again", ["finished", "undone", "stopped with one table", "stopped between workspaces"])
def test_each_workspace_keeps_its_own_sign_in_rows_and_a_second_run_changes_nothing(
    database_url: str, monkeypatch: pytest.MonkeyPatch, again: str
) -> None:
    monkeypatch.setenv("OPS_DATABASE_URL", database_url)
    config, one, two = alembic_config(), new_id("ten"), new_id("ten")
    spaces = {one: _workspace(one, partner=False), two: _workspace(two, partner=True)}

    def held() -> dict[str, Rows]:
        return {t: _on(database_url, t, lambda c, t=t: _held(c, t)) for t in spaces}

    want = {t: rows for t, (_, rows) in spaces.items()}
    command.downgrade(config, BEFORE)
    try:
        for t, (seeds, _) in spaces.items():
            _on(database_url, t, lambda c, s=seeds: _seed(c, s))
        command.upgrade(config, STEP)
        assert held() == want
        made = _on(database_url, one, _made)
        if again == "undone":
            command.downgrade(config, BEFORE)
        else:
            stops = {"stopped with one table": (one, two), "stopped between workspaces": (two,)}
            for t in stops.get(again, ()):
                part = "tables" if "table" in again else "rows"
                _on(database_url, t, lambda c, t=t, part=part: _stop(c, t, spaces[t][0], part))
            command.stamp(config, BEFORE)
        command.upgrade(config, STEP)
        assert held() == want
        assert _on(database_url, one, _made) == made
    finally:
        _on(database_url, one, lambda c: _drop(c, *MADE, "sp_id", "test_result"))
        for t in spaces:
            for name in SEEDED:
                key = "id" if name == "tenants" else "tenant_id"
                gone = _table(name, key).delete().where(sa.column(key) == t)
                _on(database_url, t, lambda c, gone=gone: c.execute(gone))
        command.stamp(config, BEFORE)
        command.upgrade(config, "head")
