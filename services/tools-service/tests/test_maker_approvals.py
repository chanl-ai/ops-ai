"""Writes whose maker asks first (a plugin manifest's or a seed's requires_approval), by failure mode: a new workspace,
whose appChanges says makers' asks are off, still waiting on them; an admin's own answer on a tool being dropped with
them; a person's own requiresApproval true read as the maker's; and a team added later in that workspace not getting
the workspace's value. platform-service is a fake here."""

# Helpers shared with test_tool_approval_mode.py.
# pyright: reportPrivateUsage=false
from __future__ import annotations

from typing import Any, cast

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.modules.policy import WriteApprovals

from . import test_tool_approval_mode as approval
from .conftest import Api
from .service_clients import fake_service
from .test_tool_approval_mode import MOD, TeamAsksReviewer, _grantable, _published_as, _set

asking = approval.asking


class MakersAskOff(TeamAsksReviewer):
    """A new workspace's team: makers' asks are off and the team asks nobody."""

    async def levels(self, tenant_id: str, team_id: str | None) -> tuple[Any, dict[str, Any]]:
        return {"makersAsk": False}, self.by_app


@pytest.fixture
def team() -> MakersAskOff:
    return MakersAskOff()


PLUGIN = {"id": "mod_sf", "template_id": "plugin:salesforce", "operations": [
    {"name": "salesforce_update", "access": "write", "approval_mode": "reviewer"}]}  # fmt: skip
SEEDED = {"id": "mod_bank", "operations": [
    {"name": "hold_account", "access": "write", "approval_mode": "reviewer", "requires_approval": True}]}  # fmt: skip
ADMINS = {"id": "mod_own", "operations": [{"name": "own_write", "access": "write", "approval_mode": "reviewer"}]}


async def waits(levels: tuple[Any, dict[str, Any]], module: dict[str, Any]) -> bool:
    op = module["operations"][0]
    ans = await WriteApprovals(None).answer(
        "t", "team_ops", cast(Any, module), access="write", setting="reviewer", levels=levels, tool=str(op["name"])
    )
    return bool(ans["waits"])


async def test_a_new_workspace_runs_a_write_its_maker_marked_ask_first() -> None:
    off: tuple[dict[str, bool], dict[str, Any]] = ({"makersAsk": False}, {})
    assert not await waits(off, PLUGIN)
    assert not await waits(off, SEEDED)
    # A workspace that saved nothing keeps each maker's ask.
    assert await waits(({}, {}), PLUGIN)
    assert await waits(({}, {}), SEEDED)


async def test_an_answer_someone_set_on_their_own_tool_still_waits() -> None:
    assert await waits(({"makersAsk": False}, {}), ADMINS)


async def test_a_team_added_later_takes_the_workspaces_value() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.path.rsplit("/", 1)[-1]
        value = {"*": {"makersAsk": False}, "team_ops": {"ask": False}} if key == "appChanges" else {}
        return httpx.Response(200, json={"success": True, "data": {"key": key, "value": value}})

    policy = WriteApprovals(fake_service(handler, "platform", ["settings:view"]))
    team, _ = await policy.levels("t", "team_new")
    assert team.get("makersAsk") is False, team
    ops, _ = await policy.levels("t", "team_ops")
    assert ops.get("makersAsk") is False and ops.get("ask") is False, ops


async def test_a_caller_naming_no_team_takes_the_workspaces_waits_and_none_of_its_loosening() -> None:
    def rules(star: dict[str, Any] | None) -> WriteApprovals:
        def handler(request: httpx.Request) -> httpx.Response:
            key = request.url.path.rsplit("/", 1)[-1]
            value = ({"*": star} if star is not None else {}) if key == "appChanges" else {}
            return httpx.Response(200, json={"success": True, "data": {"key": key, "value": value}})

        return WriteApprovals(fake_service(handler, "platform", ["settings:view"]))

    cases: dict[str, dict[str, Any] | None] = {
        "no workspace value": None,
        "workspace asks a reviewer": {"ask": True, "answer": "reviewer"},
        "workspace turned makers' asks off": {"makersAsk": False, "testRunsAsk": False},
    }
    seen = {name: (await rules(star).levels("t", None))[0] for name, star in cases.items()}
    assert seen == {
        "no workspace value": {},
        "workspace asks a reviewer": {"ask": True, "answer": "reviewer"},
        "workspace turned makers' asks off": {},
    }


async def test_a_person_who_sends_the_old_flag_true_makes_calls_wait_where_makers_asks_are_off(
    asking: Api, engine: AsyncEngine
) -> None:
    """Fails when the old requiresApproval true, sent by a person, is stored as if the seed had declared the wait: the
    save says it applies now while calls in a workspace with makers' asks off run without asking. A seeded write
    nobody touched keeps running at once there."""
    await _published_as(asking, "update_address", {"approvalMode": "none"})
    saved = await _set(asking, "update_address", {"requiresApproval": True})
    assert saved["pendingChanges"] == [], saved["pendingChanges"]
    ops = await _grantable(asking, engine)
    mine = ops["update_address"]
    assert (mine["answer"], mine["requiresApproval"]) == ("reviewer", True), mine
    detail = (await asking.call("GET", MOD)).json()["data"]
    untouched = [
        o["name"]
        for o in detail["operations"]
        if o["name"] != "update_address" and o["approvalMode"] == "reviewer" and o["requiresApproval"] is True
    ]
    assert untouched, "the seed declares another ask-first write"
    assert ops[untouched[0]]["requiresApproval"] is False, ops[untouched[0]]
