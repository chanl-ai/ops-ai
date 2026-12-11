"""A one-person workspace meets no security step: a looser tool answer applies at once there, and waits for Security
everywhere else. By failure mode: a lone first user's loosening staged for a review nobody else can give, a workspace
with a second person (or an admin opt-in) losing the review, and a reader that cannot answer dropping the review.
Driven through the real route and the real gateway; `ModuleService.people` is held by a fake, or by the real
WorkspacePeople over a fake platform-service."""

# Helpers shared with test_tool_approval_mode.py and test_tighten_applies_at_once.py.
# pyright: reportPrivateUsage=false
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.modules.policy import OPT_IN_KEY, PEOPLE_COUNT_PATH, WorkspacePeople
from ops_tools.modules.service import ModuleService

from . import test_tool_approval_mode as approval
from .conftest import Api
from .service_clients import fake_service
from .test_tighten_applies_at_once import NONE, _audit_entries, _stored
from .test_tool_approval_mode import MOD, _changes, _grantable, _op, _set

# The fixtures this file shares with test_tool_approval_mode.py.
asking = approval.asking
team = approval.team


class People(WorkspacePeople):
    """A workspace whose security steps the test decides."""

    def __init__(self, steps: bool) -> None:
        super().__init__(None)
        self.steps = steps

    async def security_steps(self, tenant_id: str) -> bool:
        return self.steps


def _platform(*, count: Any, opted_in: Any) -> WorkspacePeople:
    """The real reader over a platform-service that answers the people count and the admin's opt-in as served."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == PEOPLE_COUNT_PATH:
            if count is None:
                return httpx.Response(503, json={"success": False, "error": {"code": "unavailable", "message": "down"}})
            return httpx.Response(200, json={"success": True, "data": {"count": count}})
        if request.url.path.endswith(f"/policies/{OPT_IN_KEY}"):
            if opted_in is None:
                return httpx.Response(503, json={"success": False, "error": {"code": "unavailable", "message": "down"}})
            return httpx.Response(200, json={"success": True, "data": {"key": OPT_IN_KEY, "value": opted_in}})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": request.url.path}})

    return WorkspacePeople(fake_service(handler, "platform", ["settings:view"]))


def _unreachable() -> WorkspacePeople:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    return WorkspacePeople(fake_service(refused, "platform", ["settings:view"]))


async def _staged_as_major(asking: Api, engine: AsyncEngine) -> None:
    """The seed's tool asks a reviewer; saving it to run without asking is staged for Security and calls keep asking."""
    saved = await _set(asking, "update_address", NONE)
    assert [c["major"] for c in _changes(saved, "update_address")] == [True], saved["pendingChanges"]
    assert (await _grantable(asking, engine))["update_address"]["answer"] == "reviewer", "calls keep the old answer"
    review = await asking.call("POST", f"{MOD}/versions", json={"note": "Run unattended"})
    assert review.json()["data"]["versions"][0]["status"] == "in_review", review.text[:300]


@pytest.mark.parametrize(
    "reader",
    [lambda: People(False), lambda: _platform(count=1, opted_in=False)],
    ids=["no-security-steps", "one-person-no-opt-in"],
)
async def test_a_one_person_workspace_applies_a_loosening_at_once(
    asking: Api,
    engine: AsyncEngine,
    tenant: str,
    monkeypatch: pytest.MonkeyPatch,
    reader: Callable[[], WorkspacePeople],
) -> None:
    """Fails when a lone first user's loosening is staged for Security: they would wait on a review nobody else can
    give, and the module would carry a staged change, a baseline and an open review. Fails too when the applied change
    leaves no audit entry, or calls keep asking."""
    monkeypatch.setattr(ModuleService, "people", reader())
    audit_before = len(await _audit_entries(engine, tenant))
    saved = await _set(asking, "update_address", NONE)
    assert saved["pendingChanges"] == [], saved["pendingChanges"]
    assert not any(v["status"] == "in_review" for v in saved["versions"]), saved["versions"]
    assert (await _op(asking, "update_address"))["approvalMode"] == "none"
    mine = (await _grantable(asking, engine))["update_address"]
    assert (mine["answer"], mine["requiresApproval"]) == ("none", False), mine
    assert (await _stored(engine, tenant))["baseline"] is None, "nothing staged, so nothing to keep a baseline for"
    publish = await asking.call("POST", f"{MOD}/versions", json={"note": "Run unattended"})
    assert publish.status_code == 400 and "There are no changes to publish." in publish.text, publish.text
    [entry] = (await _audit_entries(engine, tenant))[audit_before:]
    assert entry["actor"], "names who changed it"
    assert entry["payload"]["detail"]["after"]["approvalMode"] == "none", entry["payload"]


@pytest.mark.parametrize(
    "reader",
    [lambda: People(True), lambda: _platform(count=2, opted_in=False), lambda: _platform(count=1, opted_in=True)],
    ids=["security-steps", "second-person", "admin-opt-in"],
)
async def test_a_workspace_that_meets_security_steps_stages_the_same_loosening_as_major(
    asking: Api, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, reader: Callable[[], WorkspacePeople]
) -> None:
    """Guards a regression: fails when the one-person rule reaches a workspace with a second person or an admin
    opt-in, so its loosening applies without the Security review it should wait for."""
    monkeypatch.setattr(ModuleService, "people", reader())
    await _staged_as_major(asking, engine)


@pytest.mark.parametrize(
    "reader",
    [
        lambda: WorkspacePeople(None),
        _unreachable,
        lambda: _platform(count=1, opted_in=None),
        lambda: _platform(count=None, opted_in=False),
        lambda: _platform(count=0, opted_in=False),
    ],
    ids=["no-reader", "reader-down", "opt-in-unreadable", "count-unreadable", "count-zero"],
)
async def test_a_reader_that_cannot_answer_keeps_the_review(
    asking: Api, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, reader: Callable[[], WorkspacePeople]
) -> None:
    """Strict by default: fails when a workspace whose people count or opt-in cannot be read is treated as one person,
    so a platform outage or a missing reader drops the Security review of a loosening."""
    monkeypatch.setattr(ModuleService, "people", reader())
    await _staged_as_major(asking, engine)
