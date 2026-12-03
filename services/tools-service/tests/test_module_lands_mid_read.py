"""A team's modules are read in two statements: the module rows, then their children matched against the same query.
A module committed between the two (a team.created event writing the team's defaults while a person's first page
provisions them) has children but no row in the first read; the read must leave it out, not fail the page."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, cast

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_tools.modules.seed import BUILT_IN, blank, built_in_module
from ops_tools.store.modules import Module, ModuleStore

from .test_app_credential_edit import granting
from .test_sign_in_place import APP, TEAM, admin, signin_client

NOW = datetime(2026, 11, 1, tzinfo=UTC)


@pytest.fixture
async def client(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]]
) -> AsyncIterator[httpx.AsyncClient]:
    async with signin_client(engine, seed, tenant, catalog_tools, upstream=granting()) as c:
        yield c


async def test_a_module_written_between_the_two_reads_leaves_the_page_whole(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    examples = ModuleStore._examples  # pyright: ignore[reportPrivateUsage]
    landed: list[str] = []

    async def lands_first(c: AsyncConnection, tenant_id: str, ids: list[str], within: Any = None) -> Any:
        # Runs after the module rows are read and before their children: the other writer's commit lands here.
        if within is not None and not landed:
            landed.append("mod_landed_mid_read")
            op = built_in_module(BUILT_IN[2], ["read_file"], tenant_id=tenant_id, team_id=TEAM, at=NOW)["operations"][0]
            mine = blank(
                module_id=landed[0], tenant_id=tenant_id, team_id=TEAM, owner="Platform", me="t", at=NOW,
                input={"displayName": "Landed mid-read", "name": "landed-mid-read", "type": "code"},
            )  # fmt: skip
            agg = cast(Module, {**mine, "status": "published", "operations": [{**op, "id": f"{landed[0]}_op1"}]})
            await ModuleStore(engine).put(agg, expected_revision=None, conn=c)
        return await examples(c, tenant_id, ids, within)

    monkeypatch.setattr(ModuleStore, "_examples", staticmethod(lands_first))
    page = await client.get(f"/v1/apps/{APP}", headers=admin(tenant))
    assert landed, "the module list was never read"
    assert page.status_code == 200, page.text
