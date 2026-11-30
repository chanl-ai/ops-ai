"""Migration 20261128_1200 by failure mode: an Owner outside the install's own account keeps the stored
`install.manage` row every Owner gained on 2026-11-25, so a provisioner-made account's Owner could change the shared
default model (M5); and a stored tenant id that starts with `_` passes the upgrade, or a new one is written after it,
so an account takes the install's shared scope (M8). Runs the real chain on the test database, with the policies set
aside by the revision itself, so a check that sees no rows would pass here only by reading the cells back."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from ops_service_kit.ids import new_id, now_iso

from .conftest import alembic_config

BEFORE = "20261125_1300_install_owner"
TENANT = "INSERT INTO tenants (id, name, status, allowed_domains, created_at) VALUES (:t, :t, 'active', '[]', :now)"
ROLE = (
    "INSERT INTO roles (tenant_id, id, name, builtin, description, created_at) "
    "VALUES (:t, 'owner', 'Owner', true, '', :now)"
)
CELL = (
    "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "  # the cells an Owner stored
    "VALUES (:t, 'owner', :a, 'manage', 'all')"
)
HELD = "SELECT tenant_id FROM role_permissions WHERE area = 'install' AND action = 'manage' AND tenant_id IN (:a, :b)"


async def _run(url: str, statements: list[tuple[str, dict[str, Any]]]) -> list[list[Any]]:
    engine = create_async_engine(url)
    out: list[list[Any]] = []
    try:
        async with engine.begin() as c:
            for sql, params in statements:
                result = await c.execute(sa.text(sql), params)
                out.append(list(result.all()) if result.returns_rows else [])
    finally:
        await engine.dispose()
    return out


def _owner(tenant: str, now: str) -> list[tuple[str, dict[str, Any]]]:
    # An Owner as the revision before left it: the workspace cell and the install cell, both stored.
    return [
        (TENANT, {"t": tenant, "now": now}),
        (ROLE, {"t": tenant, "now": now}),
        (CELL, {"t": tenant, "a": "workspace"}),
        (CELL, {"t": tenant, "a": "install"}),
    ]


def test_only_the_install_accounts_owner_keeps_install_manage(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    install, other, now = new_id("ten"), new_id("ten"), now_iso()
    monkeypatch.setenv("OPS_TENANCY_MODE", "multi")
    monkeypatch.setenv("OPS_BOOTSTRAP_TENANT_ID", install)
    command.downgrade(alembic_config(), BEFORE)
    try:
        asyncio.run(_run(database_url, [*_owner(install, now), *_owner(other, now)]))
    finally:
        command.upgrade(alembic_config(), "head")
    held = asyncio.run(_run(database_url, [(HELD, {"a": install, "b": other})]))[0]
    assert [r[0] for r in held] == [install]


def test_the_upgrade_stops_on_a_reserved_tenant_and_then_refuses_one(database_url: str) -> None:
    reserved, now = f"_old{new_id('t')[2:10]}", now_iso()
    command.downgrade(alembic_config(), BEFORE)
    try:
        asyncio.run(_run(database_url, [(TENANT, {"t": reserved, "now": now})]))
        with pytest.raises(RuntimeError, match=reserved):
            command.upgrade(alembic_config(), "head")
    finally:
        asyncio.run(_run(database_url, [("DELETE FROM tenants WHERE id = :t", {"t": reserved})]))
        command.upgrade(alembic_config(), "head")
    with pytest.raises(DBAPIError, match="ck_tenants_id_not_reserved"):
        asyncio.run(_run(database_url, [(TENANT, {"t": reserved, "now": now})]))
