"""Migration 20261129_0100 by failure mode: a workspace made before Builder held its own team's secrets keeps Builder's
stored rows, which decide over the seed, so without the backfill its builders still see no Add secret button; and the
cells reaching a reviewer, which the backfill must leave alone. Runs the real chain on the test database."""

from __future__ import annotations

import asyncio
from typing import Any

import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import create_async_engine

from ops_service_kit.ids import new_id, now_iso

from .conftest import alembic_config

BEFORE = "20261128_1500_team_settings_cell"


async def _run(url: str, statements: list[tuple[str, dict[str, Any]]]) -> list[list[Any]]:
    engine = create_async_engine(url)
    out: list[list[Any]] = []
    async with engine.begin() as c:
        for sql, params in statements:
            result = await c.execute(sa.text(sql), params)
            out.append(list(result.all()) if result.returns_rows else [])
    await engine.dispose()
    return out


def test_an_existing_builder_gains_the_team_secret_cells_and_a_reviewer_does_not(database_url: str) -> None:
    tenant, now = new_id("ten"), now_iso()
    command.downgrade(alembic_config(), BEFORE)
    try:
        writes: list[tuple[str, dict[str, Any]]] = [
            (
                "INSERT INTO tenants (id, name, status, allowed_domains, created_at) "
                "VALUES (:t, :t, 'active', '[]', :now)",
                {"t": tenant, "now": now},
            )
        ]
        for role in ("builder", "reviewer"):
            writes += [
                (
                    "INSERT INTO roles (tenant_id, id, name, builtin, description, created_at) "
                    "VALUES (:t, :id, :id, true, '', :now)",
                    {"t": tenant, "id": role, "now": now},
                ),
                (
                    "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
                    "VALUES (:t, :r, 'secrets_egress', 'view', 'all')",
                    {"t": tenant, "r": role},
                ),
            ]
        writes.append(("SELECT permission_version FROM tenants WHERE id = :t", {"t": tenant}))
        version_before = asyncio.run(_run(database_url, writes))[-1][0][0]
    finally:
        command.upgrade(alembic_config(), "head")

    held, version = asyncio.run(
        _run(
            database_url,
            [
                (
                    "SELECT role_id, action FROM role_permissions WHERE tenant_id = :t AND area = 'secrets_egress' "
                    "ORDER BY role_id, action",
                    {"t": tenant},
                ),
                ("SELECT permission_version FROM tenants WHERE id = :t", {"t": tenant}),
            ],
        )
    )
    assert [tuple(r) for r in held] == [
        ("builder", "create"),
        ("builder", "delete"),
        ("builder", "edit"),
        ("builder", "view"),
        ("reviewer", "view"),
    ], held
    assert version[0][0] > version_before
