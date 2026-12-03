"""Migration 20261203_0035 by failure mode: a workspace made before the `risk` area keeps its built-in roles' stored
rows, which decide over the seed, so without the backfill its admins and builders would be refused the Risk area; a
custom role gaining a cell nobody gave it; a built-in role with no stored rows gaining some, which would replace its
whole seeded grid (`effective_grids`); and a second run adding rows twice. Runs the real chain on the test database."""

from __future__ import annotations

import asyncio
from typing import Any

import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import create_async_engine

from ops_service_kit.ids import new_id, now_iso

from .conftest import alembic_config

BEFORE = "20261130_1200_chat_own_cells"
EVERY = ("decide", "delete", "edit", "manage", "publish", "run", "view", "create")


async def _run(url: str, statements: list[tuple[str, dict[str, Any]]]) -> list[list[Any]]:
    engine = create_async_engine(url)
    out: list[list[Any]] = []
    async with engine.begin() as c:
        for sql, params in statements:
            result = await c.execute(sa.text(sql), params)
            out.append(list(result.all()) if result.returns_rows else [])
    await engine.dispose()
    return out


def _held(url: str, tenant: str) -> tuple[list[tuple[str, str]], int]:
    held, version = asyncio.run(
        _run(
            url,
            [
                (
                    "SELECT role_id, action FROM role_permissions WHERE tenant_id = :t AND area = 'risk' "
                    "ORDER BY role_id, action",
                    {"t": tenant},
                ),
                ("SELECT permission_version FROM tenants WHERE id = :t", {"t": tenant}),
            ],
        )
    )
    return [(r[0], r[1]) for r in held], version[0][0]


def test_stored_builtin_roles_gain_the_risk_cells_once_and_no_other_role_does(database_url: str) -> None:
    stored, unstored, now = new_id("ten"), new_id("ten"), now_iso()
    command.downgrade(alembic_config(), BEFORE)
    try:
        writes: list[tuple[str, dict[str, Any]]] = []
        for tenant in (stored, unstored):
            writes.append(
                (
                    "INSERT INTO tenants (id, name, status, allowed_domains, created_at) "
                    "VALUES (:t, :t, 'active', '[]', :now)",
                    {"t": tenant, "now": now},
                )
            )
        # In `stored`, each role has rows of its own; loan_officer is a team's own role. In `unstored`, Reviewer has
        # a role row and no cells, so its seed decides and must stay that way.
        for tenant, role, builtin, cells in (
            (stored, "admin", True, [("agents", "view")]),
            (stored, "builder", True, [("agents", "view")]),
            (stored, "reviewer", True, [("agents", "view")]),
            (stored, "viewer", True, [("agents", "view")]),
            (stored, "chat_user", True, [("chat", "run")]),
            (stored, "loan_officer", False, [("agents", "view")]),
            (unstored, "reviewer", True, []),
        ):
            writes.append(
                (
                    "INSERT INTO roles (tenant_id, id, name, builtin, description, created_at) "
                    "VALUES (:t, :id, :id, :b, '', :now)",
                    {"t": tenant, "id": role, "b": builtin, "now": now},
                )
            )
            writes += [
                (
                    "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
                    "VALUES (:t, :r, :a, :x, 'all')",
                    {"t": tenant, "r": role, "a": a, "x": x},
                )
                for a, x in cells
            ]
        writes.append(("SELECT permission_version FROM tenants WHERE id = :t", {"t": stored}))
        version_before = asyncio.run(_run(database_url, writes))[-1][0][0]
    finally:
        command.upgrade(alembic_config(), "head")

    held, version = _held(database_url, stored)
    expected = sorted(
        [("admin", x) for x in EVERY]
        + [("builder", x) for x in EVERY]
        + [("reviewer", x) for x in ("view", "run", "decide")]
        + [("viewer", "view")]
    )
    assert held == expected, held
    assert version > version_before
    assert _held(database_url, unstored)[0] == []

    # A second run adds nothing.
    command.stamp(alembic_config(), BEFORE)
    command.upgrade(alembic_config(), "head")
    assert _held(database_url, stored)[0] == expected
