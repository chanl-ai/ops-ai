"""A publish request lists what changed since the live version (or only Created when nothing was ever live), also
when an earlier request on the same agent was rejected and the agent was saved again before asking once more."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from httpx import AsyncClient

from ..saves import save_agent
from .test_agent_registry import _app  # pyright: ignore[reportPrivateUsage]

KIM = {"X-Dev-User": "kim@harborpine.example"}


def _ok(r: Any, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()["data"]


async def _reject(c: AsyncClient, request_id: str) -> None:
    body = {"decision": "rejected", "reason": "Say what it refuses"}
    _ok(await c.post(f"/v1/publish-requests/{request_id}/decision", json=body, headers=KIM))


async def test_a_request_after_a_rejected_one_lists_every_change_since_the_live_version(tmp_path: Path) -> None:
    async with _app(str(tmp_path / "db.sqlite"), registry_auto_approve=False) as c:
        agent = _ok(await c.post("/v1/agents", json={"name": "Checker", "role": "Checks"}), 201)
        aid = agent["id"]
        live = _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 1}), 201)
        _ok(await c.post(f"/v1/publish-requests/{live['id']}/decision", json={"decision": "approved"}, headers=KIM))

        first = _ok(await save_agent(c, aid, {"instructions": "Refuse refunds over 500."}))
        asked = _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": first["version"]}), 201)
        await _reject(c, asked["id"])

        second = _ok(await save_agent(c, aid, {"role": "Checks refunds"}))
        again = _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": second["version"]}), 201)

    sent = again["agentPublish"]
    assert sent["fromVersion"] == 1
    assert sorted(sent["changes"]) == ["Changed instructions", "Changed role"]


async def test_a_request_after_a_rejected_one_on_an_agent_never_published_lists_only_created(tmp_path: Path) -> None:
    async with _app(str(tmp_path / "db.sqlite"), registry_auto_approve=False) as c:
        agent = _ok(await c.post("/v1/agents", json={"name": "Checker", "role": "Checks"}), 201)
        aid = agent["id"]
        asked = _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 1}), 201)
        await _reject(c, asked["id"])

        edited = _ok(await save_agent(c, aid, {"role": "Checks refunds"}))
        again = _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": edited["version"]}), 201)

    sent = again["agentPublish"]
    assert sent["fromVersion"] is None
    assert sent["changes"] == ["Created"]
