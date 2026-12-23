"""The revision that resets stored self-approval to Admin only (owner, 23 November), by failure mode: a team that
turned self-approval on keeps it; a tenant that stored nothing reads 1.1.0's default (on) after a rollback; a reset
leaves no audit row; a second run writes again; on SQL Server, a migration that sees no tenant resets nothing. Runs
the real chain on each test database, rows written and read in their tenant's context and the chain run with none."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import create_async_engine

from ops_access import requester_may_decide
from ops_service_kit.ids import new_id, now_iso

from .conftest import alembic_config
from .test_self_approval_migration import _run  # pyright: ignore[reportPrivateUsage]

REVISION = "20261220_1300_self_approve_reset"
BEFORE = "20261220_1200_self_approval_cell"
# `key` is reserved in T-SQL, so the column is named through SQLAlchemy, which quotes it.
policies = sa.table(
    "policies",
    sa.column("tenant_id", sa.String),
    sa.column("key", sa.String),
    sa.column("value", sa.JSON),
    sa.column("updated_by", sa.String),
    sa.column("updated_at", sa.String),
)
audit = sa.table(
    "audit_entries",
    sa.column("tenant_id", sa.String),
    sa.column("actor", sa.String),
    sa.column("target_id", sa.String),
    sa.column("detail", sa.JSON),
)


def _value(raw: Any) -> Any:
    return json.loads(raw) if isinstance(raw, str) else raw


def _state(url: str, tenants: list[str]) -> tuple[dict[str, Any], dict[str, Any], list[tuple[str, str | None]]]:
    values: dict[str, Any] = {}
    floors: dict[str, Any] = {}
    entries: list[tuple[str, str | None]] = []
    for tenant in tenants:
        rows, floor, written = asyncio.run(
            _run(
                url,
                tenant,
                [
                    (
                        sa.select(policies.c.value).where(
                            policies.c.tenant_id == tenant, policies.c.key == "requesterMayDecide"
                        ),
                        {},
                    ),
                    (
                        sa.select(policies.c.value).where(
                            policies.c.tenant_id == tenant, policies.c.key == "approvalsFloor"
                        ),
                        {},
                    ),
                    (
                        sa.select(audit.c.detail).where(
                            audit.c.tenant_id == tenant,
                            audit.c.actor == f"migration:{REVISION}",
                            audit.c.target_id == "requesterMayDecide",
                        ),
                        {},
                    ),
                ],
            )
        )
        # At most one row per tenant and key (the primary key).
        values.update((tenant, _value(v)) for (v,) in rows)
        floors.update((tenant, _value(v)) for (v,) in floor)
        entries += [(tenant, _value(d)["team"]) for (d,) in written]
    return values, floors, sorted(entries, key=str)


def _again(url: str) -> None:
    path = Path(__file__).resolve().parents[1] / f"migrations/versions/{REVISION}.py"
    spec = importlib.util.spec_from_file_location(REVISION, path)
    assert spec and spec.loader
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)

    async def go() -> None:
        engine = create_async_engine(url)
        async with engine.begin() as c:
            await c.run_sync(revision.reset)
        await engine.dispose()

    asyncio.run(go())


def test_every_team_reads_admin_only_after_the_revision_with_one_audit_row_per_reset(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The chain runs where the rows are: env.py reads the URL from Settings.
    monkeypatch.setenv("OPS_DATABASE_URL", database_url)
    stored, empty, now = new_id("ten"), new_id("ten"), now_iso()
    command.downgrade(alembic_config(), BEFORE)
    try:
        for t in (stored, empty):
            writes: list[tuple[Any, dict[str, Any]]] = [
                (
                    "INSERT INTO tenants (id, name, status, allowed_domains, created_at) "
                    "VALUES (:t, :t, 'active', '[]', :now)",
                    {"t": t, "now": now},
                )
            ]
            if t == stored:
                writes += [
                    (
                        policies.insert().values(
                            tenant_id=t, key=key, value=value, updated_by="dana@lending.test", updated_at=now
                        ),
                        {},
                    )
                    for key, value in (
                        ("requesterMayDecide", {"lending": True, "claims": {"reviews": True}}),
                        ("approvalsFloor", {"requesterMayDecide": False, "appChanges": "reviewer"}),
                    )
                ]
            asyncio.run(_run(database_url, t, writes))
    finally:
        command.upgrade(alembic_config(), "head")
    values, floors, audit = _state(database_url, [stored, empty])
    # Read as a 1.1.0 tools-service reads it: a team that stored on, one per area, and one that stored nothing.
    for tenant, team in ((stored, "lending"), (stored, "claims"), (stored, "outage"), (empty, "outage")):
        assert requester_may_decide(values[tenant], team, "reviews", floors.get(tenant)) is False, (tenant, team)
    assert floors[stored] == {"appChanges": "reviewer"}
    # One row per team that stored a value, one per tenant default.
    assert audit == sorted([(stored, "lending"), (stored, "claims"), (stored, None), (empty, None)], key=str)
    _again(database_url)
    assert _state(database_url, [stored, empty]) == (values, floors, audit)


def test_two_tenants_each_get_back_their_own_values_after_up_down_up_down(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_DATABASE_URL", database_url)
    lending, outage, empty, now = new_id("ten"), new_id("ten"), new_id("ten"), now_iso()
    before = {
        lending: {
            "requesterMayDecide": {"lending": True, "claims": {"reviews": True}},
            "approvalsFloor": {"requesterMayDecide": False, "appChanges": "reviewer"},
        },
        outage: {"requesterMayDecide": {"outage": True}},
        empty: {},
    }
    command.downgrade(alembic_config(), BEFORE)
    try:
        for tenant, stored in before.items():
            writes: list[tuple[Any, dict[str, Any]]] = [
                (
                    "INSERT INTO tenants (id, name, status, allowed_domains, created_at) "
                    "VALUES (:t, :t, 'active', '[]', :now)",
                    {"t": tenant, "now": now},
                )
            ]
            writes += [
                (
                    policies.insert().values(
                        tenant_id=tenant, key=key, value=value, updated_by="dana@lending.test", updated_at=now
                    ),
                    {},
                )
                for key, value in stored.items()
            ]
            asyncio.run(_run(database_url, tenant, writes))
        tenants = [lending, outage, empty]
        command.upgrade(alembic_config(), "head")
        command.downgrade(alembic_config(), BEFORE)
        values, floors, _ = _state(database_url, tenants)
        # `*` is off unless the restored value set it: a value with no `*` would read the default, on.
        assert values == {t: {**s.get("requesterMayDecide", {}), "*": False} for t, s in before.items()}
        assert floors == {lending: before[lending]["approvalsFloor"]}
        # A value changes while the revision is rolled back; the next rollback restores the latest run's entry.
        edited = {"lending": True, "claims": True}
        asyncio.run(
            _run(
                database_url,
                lending,
                [
                    (
                        policies.update()
                        .where(policies.c.tenant_id == lending, policies.c.key == "requesterMayDecide")
                        .values(value=edited),
                        {},
                    )
                ],
            )
        )
        command.upgrade(alembic_config(), "head")
        command.downgrade(alembic_config(), BEFORE)
        values, floors, _ = _state(database_url, tenants)
        assert values == {
            lending: {**edited, "*": False},
            outage: {"outage": True, "*": False},
            empty: {"*": False},
        }
        assert floors == {lending: before[lending]["approvalsFloor"]}
    finally:
        command.upgrade(alembic_config(), "head")


def test_a_tenant_with_no_stored_value_reads_admin_only_after_the_downgrade(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_DATABASE_URL", database_url)
    valued, late, now = new_id("ten"), new_id("ten"), now_iso()
    tenant_row = (
        "INSERT INTO tenants (id, name, status, allowed_domains, created_at) VALUES (:t, :t, 'active', '[]', :now)"
    )
    command.downgrade(alembic_config(), BEFORE)
    try:
        asyncio.run(
            _run(
                database_url,
                valued,
                [
                    (tenant_row, {"t": valued, "now": now}),
                    (
                        policies.insert().values(
                            tenant_id=valued,
                            key="requesterMayDecide",
                            value={"lending": True},
                            updated_by="dana@lending.test",
                            updated_at=now,
                        ),
                        {},
                    ),
                ],
            )
        )
        command.upgrade(alembic_config(), "head")
        # Created after the upgrade, so the revision never saw it and wrote no audit entry for it.
        asyncio.run(_run(database_url, late, [(tenant_row, {"t": late, "now": now})]))
        command.downgrade(alembic_config(), BEFORE)
        values, _, _ = _state(database_url, [valued, late])
        # No stored value reads 1.1.0's default, on: anyone there could approve their own requests.
        assert values.get(late) == {"*": False}
        assert values[valued] == {"lending": True, "*": False}
    finally:
        command.upgrade(alembic_config(), "head")


def _seed_policies(url: str, tenant: str, stored: dict[str, Any]) -> None:
    now = now_iso()
    writes: list[tuple[Any, dict[str, Any]]] = [
        (
            "INSERT INTO tenants (id, name, status, allowed_domains, created_at) VALUES (:t, :t, 'active', '[]', :now)",
            {"t": tenant, "now": now},
        )
    ]
    writes += [
        (
            policies.insert().values(
                tenant_id=tenant, key=key, value=value, updated_by="dana@lending.test", updated_at=now
            ),
            {},
        )
        for key, value in stored.items()
    ]
    asyncio.run(_run(url, tenant, writes))


def _set_policy(url: str, tenant: str, key: str, value: Any) -> None:
    update = (
        policies.update()
        .where(policies.c.tenant_id == tenant, policies.c.key == key)
        .values(value=value, updated_by="sam@lending.test", updated_at=now_iso())
    )
    asyncio.run(_run(url, tenant, [(update, {})]))


@pytest.fixture
def own_database(database_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A database no other test has written to (a clone of the suite's template, made by scripts/test_db.py), with
    OPS_DATABASE_URL pointing at it. In a shared one, another test's tenant writes audit entries in the second upgrade,
    which makes that run the latest and hides an earlier run's entries from this test's tenant."""
    if sa.engine.make_url(database_url).get_backend_name() != "postgresql":
        pytest.skip("clones a PostgreSQL template")
    url = sa.engine.make_url(database_url)
    own = url.set(database=f"{url.database}_{new_id('own')[-8:]}").render_as_string(hide_password=False)
    script = next(
        p / "scripts" / "test_db.py"
        for p in Path(__file__).resolve().parents
        if (p / "scripts" / "test_db.py").exists()
    )
    subprocess.run(
        [sys.executable, str(script), own, "--service", "platform-service"],
        check=True,
        capture_output=True,
    )
    monkeypatch.setenv("OPS_DATABASE_URL", own)
    try:
        yield own
    finally:
        admin = create_async_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")

        async def drop() -> None:
            async with admin.connect() as c:
                await c.execute(sa.text(f'DROP DATABASE IF EXISTS "{sa.engine.make_url(own).database}" WITH (FORCE)'))
            await admin.dispose()

        asyncio.run(drop())


def test_a_value_a_person_set_after_the_first_downgrade_survives_the_second(own_database: str) -> None:
    url = own_database
    tenant = new_id("ten")
    command.downgrade(alembic_config(), BEFORE)
    _seed_policies(url, tenant, {"requesterMayDecide": True})
    command.upgrade(alembic_config(), "head")
    command.downgrade(alembic_config(), BEFORE)
    # A plain true is stored by its parts: the workspace default.
    assert _state(url, [tenant])[0] == {tenant: {"*": True}}
    _set_policy(url, tenant, "requesterMayDecide", {"*": False})
    command.upgrade(alembic_config(), "head")
    command.downgrade(alembic_config(), BEFORE)
    # The first run's entry says the value was on; the person's later choice is the one that stands.
    assert _state(url, [tenant])[0] == {tenant: {"*": False}}


def test_an_app_changes_edit_made_after_the_upgrade_survives_the_downgrade(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_DATABASE_URL", database_url)
    tenant = new_id("ten")
    command.downgrade(alembic_config(), BEFORE)
    try:
        _seed_policies(
            database_url,
            tenant,
            {
                "requesterMayDecide": {"lending": True},
                "approvalsFloor": {"requesterMayDecide": False, "appChanges": "reviewer"},
            },
        )
        command.upgrade(alembic_config(), "head")
        _set_policy(database_url, tenant, "approvalsFloor", {"appChanges": "admin"})
        command.downgrade(alembic_config(), BEFORE)
        # Only the self-approval part goes back; the app-change part keeps the edit.
        assert _state(database_url, [tenant])[1] == {tenant: {"requesterMayDecide": False, "appChanges": "admin"}}
    finally:
        command.upgrade(alembic_config(), "head")


def test_a_team_only_value_gets_the_workspace_default_off_and_a_stored_default_stays(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_DATABASE_URL", database_url)
    teams_only, with_default = new_id("ten"), new_id("ten")
    command.downgrade(alembic_config(), BEFORE)
    try:
        _seed_policies(database_url, teams_only, {"requesterMayDecide": {"team_ops": True}})
        _seed_policies(database_url, with_default, {"requesterMayDecide": {"*": True, "team_ops": True}})
        command.upgrade(alembic_config(), "head")
        command.downgrade(alembic_config(), BEFORE)
        values = _state(database_url, [teams_only, with_default])[0]
        # A value with no `*` reads the workspace default, on, in 1.3.0: other teams could approve their own requests.
        assert values[teams_only] == {"team_ops": True, "*": False}
        assert values[with_default] == {"*": True, "team_ops": True}
    finally:
        command.upgrade(alembic_config(), "head")


def test_a_team_id_that_exists_only_in_another_workspace_is_not_looked_up_across_workspaces(own_database: str) -> None:
    url = own_database
    mine, other, team, now = new_id("ten"), new_id("ten"), new_id("team"), now_iso()
    command.downgrade(alembic_config(), BEFORE)
    tenant = "INSERT INTO tenants (id, name, status, allowed_domains, created_at) VALUES (:t, :t, 'active', '[]', :now)"
    _seed_policies(url, mine, {"requesterMayDecide": {team: True}})
    asyncio.run(
        _run(
            url,
            other,
            [
                (tenant, {"t": other, "now": now}),
                (
                    "INSERT INTO teams (id, tenant_id, name, name_key, owner_groups, scope, created_at) "
                    "VALUES (:id, :t, 'Ops', 'ops', '[]', 'owned', :now)",
                    {"id": team, "t": other, "now": now},
                ),
            ],
        )
    )
    team_row = "SELECT * FROM teams WHERE id = :id"
    (team_before,) = asyncio.run(_run(url, other, [(team_row, {"id": team})]))
    # A team id is unique in the database, so the policy names a team of the other workspace and none of its own.
    command.upgrade(alembic_config(), "head")
    (entries,) = asyncio.run(
        _run(
            url,
            mine,
            [
                (
                    "SELECT team_id, detail FROM audit_entries WHERE tenant_id = :t AND actor = :a "
                    "AND target_id = 'requesterMayDecide'",
                    {"t": mine, "a": f"migration:{REVISION}"},
                )
            ],
        )
    )
    # One entry names the team in its detail and links no team, since its workspace has none by that id; the other
    # records the workspace default added as false.
    assert sorted(((t, _value(d)["team"]) for t, d in entries), key=str) == sorted(
        [(None, None), (None, team)], key=str
    )
    (team_after,) = asyncio.run(_run(url, other, [(team_row, {"id": team})]))
    assert [tuple(r) for r in team_after] == [tuple(r) for r in team_before] != []
