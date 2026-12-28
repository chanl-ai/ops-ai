"""A link to an app account, on both databases, by failure mode: a deletion clears the link of the account's own team
and changes no other row, and a link to another team's live account is kept."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_store import isolation
from ops_tools.store.connections import ConnectionStore, NewAccount
from ops_tools.store.plugin_bindings import PluginBindings, plugin_bindings

ROLE = "ops_tools_tenant"
TEAM, OTHER = "team_cards", "team_ops"
PLUGIN, ACCOUNT = "test.desk", "ca_desk"


@pytest.fixture
def engine(both_engine: AsyncEngine) -> AsyncEngine:
    """This file runs on PostgreSQL and SQL Server (conftest.database_url)."""
    return both_engine


async def _linked(engine: AsyncEngine, tenant: str) -> tuple[ConnectionStore, PluginBindings]:
    """TEAM holds the account, and TEAM and OTHER both link the app to it."""
    now = datetime.now(UTC)
    row: NewAccount = {
        "tenant_id": tenant,
        "id": ACCOUNT,
        "app_id": f"plugin:{PLUGIN}",
        "team_id": TEAM,
        "name": "Desk",
        "auth_kind": "oauth2_auth_code",
        "sign_in": "team",
        "team_backup": False,
        "status": "healthy",
        "revision": 1,
        "created_by": "t",
        "created_at": now,
        "updated_by": "t",
        "updated_at": now,
    }
    store, links = ConnectionStore(engine), PluginBindings(engine)
    with isolation.scope(tenant, TEAM):
        assert await store.create(row, actor="t", at=now)
    for team in (TEAM, OTHER):
        await links.put(tenant, team, PLUGIN, enabled=True, connection_id=ACCOUNT, settings={}, by="t")
    return store, links


async def _stored(engine: AsyncEngine, tenant: str, team: str) -> str | None:
    """The link as the row holds it, before the store reads a gone account as none."""
    t = plugin_bindings.c
    q = sa.select(t.connection_id).where(t.tenant_id == tenant, t.team_id == team, t.plugin_id == PLUGIN)
    with isolation.scope(tenant, team):
        async with isolation.isolated_tx(engine, role=ROLE) as c:
            return (await c.execute(q)).scalar_one()


async def test_a_link_to_another_teams_live_account_is_kept(engine: AsyncEngine, tenant: str) -> None:
    _, links = await _linked(engine, tenant)
    for team in (TEAM, OTHER):
        found = await links.get(tenant, team, PLUGIN)
        assert found is not None and found.connection_id == ACCOUNT, (team, found)


async def test_several_accounts_are_named_at_once_and_a_gone_one_is_left_out(engine: AsyncEngine, tenant: str) -> None:
    store, _ = await _linked(engine, tenant)
    with isolation.scope(tenant, OTHER):
        named = await store.names_anywhere(tenant, [ACCOUNT, "ca_gone", "ca_other"])
    assert named == {ACCOUNT: "Desk"}, named


async def test_deleting_an_account_clears_its_own_teams_link_and_no_other_row(engine: AsyncEngine, tenant: str) -> None:
    store, links = await _linked(engine, tenant)
    with isolation.scope(tenant, TEAM):
        assert await store.delete(tenant, ACCOUNT, actor="t", at=datetime.now(UTC)) is not None
    assert await _stored(engine, tenant, TEAM) is None
    assert await _stored(engine, tenant, OTHER) == ACCOUNT
    left = await links.get(tenant, OTHER, PLUGIN)
    assert left is not None and left.connection_id is None and left.enabled, left
