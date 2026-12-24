"""Migration 20261130_1200 by failure mode: every role a person chats in (a built-in one with stored rows, or a team's
own role) gains own-scope `chat.edit` and `chat.delete`, or its people lose rename, pin and hide on their own threads;
and a role with no stored rows is left alone, because two stored rows would replace its whole seeded grid
(`effective_grids`). Runs the real chain on the test database."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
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


def test_chatting_roles_gain_own_chat_changes_and_an_unstored_role_keeps_its_seed(
    database_url: str, request: pytest.FixtureRequest
) -> None:
    tenant, now = new_id("ten"), now_iso()
    # Read at this migration's own revision, so a later migration's rows are not counted; the database goes back to head.
    request.addfinalizer(lambda: command.upgrade(alembic_config(), "head"))
    command.downgrade(alembic_config(), BEFORE)
    try:
        writes: list[tuple[str, dict[str, Any]]] = [
            (
                "INSERT INTO tenants (id, name, status, allowed_domains, created_at) "
                "VALUES (:t, :t, 'active', '[]', :now)",
                {"t": tenant, "now": now},
            )
        ]
        # reviewer: built in, stored rows. loan_officer: a team's own role. viewer: built in, no stored rows (seeded).
        # auditor: a team's own role that cannot chat.
        for role, builtin, cells in (
            ("reviewer", True, [("chat", "view", "own"), ("chat", "run", "own")]),
            ("loan_officer", False, [("chat", "view", "own"), ("chat", "run", "own")]),
            ("viewer", True, []),
            ("auditor", False, [("cases", "view", "all")]),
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
                    "VALUES (:t, :r, :a, :x, :s)",
                    {"t": tenant, "r": role, "a": a, "x": x, "s": s},
                )
                for a, x, s in cells
            ]
        asyncio.run(_run(database_url, writes))
    finally:
        command.upgrade(alembic_config(), "20261130_1200_chat_own_cells")

    (held,) = asyncio.run(
        _run(
            database_url,
            [
                (
                    "SELECT role_id, action, scope FROM role_permissions WHERE tenant_id = :t AND area = 'chat' "
                    "AND action IN ('edit', 'delete') ORDER BY role_id, action",
                    {"t": tenant},
                )
            ],
        )
    )
    assert [tuple(r) for r in held] == [
        ("loan_officer", "delete", "own"),
        ("loan_officer", "edit", "own"),
        ("reviewer", "delete", "own"),
        ("reviewer", "edit", "own"),
    ], held
