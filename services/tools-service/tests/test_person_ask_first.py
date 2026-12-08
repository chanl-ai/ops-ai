"""A person's "ask first" on a write, against a team whose makersAsk is off (the default for a new workspace), by
failure mode: the person's answer dropped as if it were the maker's seeded wait; the maker's seeded wait no longer
dropped; and a setting saved before the fix (approval_mode reviewer beside requires_approval true) read as a maker's.
Driven through the real PATCH, publish and grantable-operations routes; the team's switches are held by a fake."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.modules.policy import WriteApprovals
from ops_tools.modules.seed import load
from ops_tools.store.modules import ModuleStore

from .conftest import Api, build_app, opa_client, service_headers

MOD = "/mod_core_banking"


class Team(WriteApprovals):
    """A new workspace's team: no switch of its own on writes, makersAsk as the test sets it."""

    def __init__(self) -> None:
        super().__init__(None)
        self.makers_ask: bool | None = False

    async def levels(self, tenant_id: str, team_id: str | None) -> tuple[Any, dict[str, Any]]:
        _ = (tenant_id, team_id)
        team: dict[str, Any] = {}
        if self.makers_ask is not None:
            team["makersAsk"] = self.makers_ask
        return team, {}


@pytest.fixture
def team() -> Team:
    return Team()


@pytest.fixture
async def api_with_team(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]], team: Team
) -> AsyncIterator[Api]:
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    async with opa_client() as opa:
        app = build_app(engine, seed, tenant, opa=opa, write_approvals=team)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools") as c,
        ):
            yield Api(c, tenant)


async def _waits(api: Api, tool: str) -> bool:
    r = await api.client.get("/v1/grantable-operations", headers=service_headers(api.tenant))
    assert r.status_code == 200, r.text
    return bool(next(o for o in r.json()["data"] if o["name"] == tool)["requiresApproval"])


async def _person_sets(api: Api, tool: str, body: dict[str, Any]) -> None:
    detail = (await api.call("GET", MOD)).json()["data"]
    op = next(o for o in detail["operations"] if o["name"] == tool)
    saved = await api.call("PATCH", f"{MOD}/operations/{op['id']}", json=body)
    assert saved.status_code == 200, saved.text


async def test_a_persons_ask_first_holds_the_write_whether_makers_ask_or_not(api_with_team: Api, team: Team) -> None:
    # The tool's own wait is cleared first, so the only answer on it is the one a person gives next.
    await _person_sets(api_with_team, "update_address", {"approvalMode": None})
    await _person_sets(api_with_team, "update_address", {"requiresApproval": True})
    assert (await api_with_team.call("POST", f"{MOD}/versions", json={"note": "Ask first"})).status_code == 200
    for makers_ask in (False, True):
        team.makers_ask = makers_ask
        assert await _waits(api_with_team, "update_address"), f"makersAsk {makers_ask}: the person's ask was dropped"


async def test_a_makers_seeded_wait_is_dropped_when_makers_ask_is_off(api_with_team: Api, team: Team) -> None:
    # Guard: passes on develop today. send_reply is a seeded write that declares its own wait (requires_approval
    # true beside approval_mode reviewer) and nobody set it.
    team.makers_ask = True
    assert await _waits(api_with_team, "send_reply")
    team.makers_ask = False
    assert not await _waits(api_with_team, "send_reply")


async def test_a_setting_saved_before_the_fix_holds(api_with_team: Api, team: Team, engine: AsyncEngine) -> None:
    # The row a person's ask-first left behind before the fix: approval_mode reviewer and requires_approval true on a
    # write the seed never declared as waiting (open_case).
    store = ModuleStore(engine)
    module = next(
        m for m in await store.all(api_with_team.tenant) if any(o["name"] == "open_case" for o in m["operations"])
    )
    op = next(o for o in module["operations"] if o["name"] == "open_case")
    op["approval_mode"] = "reviewer"
    op["requires_approval"] = True
    await store.put(module, expected_revision=module["revision"])
    team.makers_ask = False
    assert await _waits(api_with_team, "open_case")


async def test_a_saved_setting_on_a_workspaces_own_tool_holds(
    api_with_team: Api, team: Team, engine: AsyncEngine
) -> None:
    # The same pre-fix row on a tool no seed declares at all (a workspace's own module), so no declaration can say
    # it was the maker's.
    store = ModuleStore(engine)
    module = next(
        m for m in await store.all(api_with_team.tenant) if any(o["name"] == "open_case" for o in m["operations"])
    )
    custom = next(o for o in module["operations"] if o["name"] == "open_case").copy()
    custom["id"] = f"{custom['id']}_custom"
    custom["tool_id"] = "tl_file_claim"
    custom["name"] = "file_claim"
    custom["approval_mode"] = "reviewer"
    custom["requires_approval"] = True
    module["operations"].append(custom)
    await store.put(module, expected_revision=module["revision"])
    team.makers_ask = False
    assert await _waits(api_with_team, "file_claim")
