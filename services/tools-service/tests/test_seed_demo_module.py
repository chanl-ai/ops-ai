"""The dev seed (no agents catalogue) writes no team-wide "Runtime demo tools" module, by failure mode: a fresh database
gets one that every team's tools picker then lists, and a database an earlier seed wrote keeps it. The platform's
own open_case stays offered, from the Platform tools module (`ensure_platform_tools`)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_store import isolation
from ops_store.team_scope import acting_as
from ops_tools.modules.seed import (
    PLATFORM_TOOLS,
    RUNTIME_MODULE,
    catalog_titles,
    ensure_platform_tools,
    load,
    runtime_module,
)
from ops_tools.store.modules import ModuleStore


@pytest.mark.parametrize("written_before", [False, True])
async def test_the_dev_seed_leaves_no_team_wide_runtime_demo_module(
    engine: AsyncEngine, seed: dict[str, Any], written_before: bool
) -> None:
    tenant, now = f"t_{uuid4().hex[:10]}", datetime.now(UTC)
    store = ModuleStore(engine)
    store.titles = catalog_titles(None)
    if written_before:
        old = runtime_module(PLATFORM_TOOLS[:1], tenant_id=tenant, team_id=None, me=seed["currentUser"], at=now)
        with isolation.tenant_wide("TESTS", tenant_id=tenant), acting_as(None):
            await store.put(old, expected_revision=None, seeded=True)
    with isolation.tenant_wide("TESTS", tenant_id=tenant):
        await load(store, seed, tenant_id=tenant, now=now, catalog=None)
        await ensure_platform_tools(store, tenant_id=tenant, at=now)
        held = await store.all_teams(tenant)
        assert RUNTIME_MODULE not in {m["id"] for m in held}
        assert "open_case" in await store.names_taken(tenant, ["open_case"], None)
