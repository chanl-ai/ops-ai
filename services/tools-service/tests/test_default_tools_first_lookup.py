"""A team's default tools from its first request on, by failure mode: a second request while the first is open, or after
it failed, finds none of them until the process restarts; and a request that saves them waits for its own transaction,
so the Apps page or a turn-on never answers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_plugin_sdk.loader import Loaded
from ops_store import isolation
from ops_tools.defaults import DEFAULTS_VERSION
from ops_tools.plugins.host import PluginHost, module_id_of
from ops_tools.registry import ToolRegistry
from ops_tools.store.connections import ConnectionStore
from ops_tools.store.modules import ModuleStore
from ops_tools.store.plugin_bindings import PluginBindings
from ops_tools.store.team_defaults import TeamDefaults

from .plugin_desk import plugin as desk
from .test_sign_in_place import APP, admin, signin_client
from .test_sign_in_place import TEAM as SIGNED_IN_TEAM

TEAM = "team_new"
# A request that waits for its own transaction never ends; one that does not ends well inside this.
ANSWERS_S = 20


@pytest.fixture
def engine(both_engine: AsyncEngine) -> AsyncEngine:
    """This file's tests run on PostgreSQL and SQL Server (conftest.database_url)."""
    return both_engine


@pytest.fixture
async def client(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> AsyncIterator[httpx.AsyncClient]:
    async with signin_client(engine, seed, tenant, catalog_tools) as c:
        yield c


@pytest.mark.parametrize("fails", [False, True], ids=["first_request_ends_well", "first_request_fails"])
async def test_default_tools_are_there_for_a_second_lookup(
    local_catalog: Any, store: ModuleStore, tenant: str, fails: bool
) -> None:
    registry = ToolRegistry(local_catalog, store)

    async def lookup() -> tuple[bool, int]:
        async with isolation.request_transaction():
            reply = await registry.resolve("send_reply", tenant_id=tenant, team_id=TEAM)
            return reply is not None, len(await registry.grantable(tenant))

    first = during = (False, -1)
    with isolation.scope(tenant, TEAM):
        try:
            async with isolation.request_transaction():
                first = (True, len(await registry.grantable(tenant)))
                during = await asyncio.wait_for(asyncio.create_task(lookup()), ANSWERS_S)
                if fails:
                    raise RuntimeError("the first request fails")
        except RuntimeError:
            pass
        after = await lookup()
    assert first[1] > 0 and (during, after) == (first, first)


@pytest.mark.parametrize("fails", [False, True], ids=["first_request_ends_well", "first_request_fails"])
async def test_a_plugins_tools_are_there_for_a_second_lookup(engine: AsyncEngine, tenant: str, fails: bool) -> None:
    modules = ModuleStore(engine)
    host = PluginHost(modules, PluginBindings(engine), {}, [Loaded("desk", desk, None)], ConnectionStore(engine))

    async def lookup() -> int:
        await host.ensure(tenant, datetime.now(UTC))
        row = await modules.get(tenant, module_id_of(desk.manifest))
        return len(row["operations"]) if row else 0

    async def request() -> int:
        async with isolation.request_transaction():
            return await lookup()

    first = during = -1
    with isolation.scope(tenant, TEAM):
        try:
            async with isolation.request_transaction():
                first = await lookup()
                during = await asyncio.wait_for(asyncio.create_task(request()), ANSWERS_S)
                if fails:
                    raise RuntimeError("the first request fails")
        except RuntimeError:
            pass
        after = await request()
    assert first > 0 and (during, after) == (first, first)


async def test_the_apps_page_answers_a_team_on_older_defaults(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    await TeamDefaults(engine).record(tenant, SIGNED_IN_TEAM, 0, datetime.now(UTC))
    page = await asyncio.wait_for(client.get("/v1/apps", headers=admin(tenant)), ANSWERS_S)
    assert page.status_code == 200 and APP in {a["id"] for a in page.json()["data"]["data"]}, page.text


async def test_turning_an_app_on_answers_as_the_first_request(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    await TeamDefaults(engine).record(tenant, SIGNED_IN_TEAM, DEFAULTS_VERSION, datetime.now(UTC))
    body = {"enabled": True, "settings": {"login_url": "https://login.signin.test/oauth2"}}
    on = await asyncio.wait_for(client.put(f"/v1/apps/{APP}/team", json=body, headers=admin(tenant)), ANSWERS_S)
    assert on.status_code == 200 and on.json()["data"]["plugin"]["teamOn"], on.text
