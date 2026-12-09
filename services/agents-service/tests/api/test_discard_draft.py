"""Discarding an agent's draft takes the agent back to its live version, by failure mode: the draft stays after the
person asks to drop it (F1); the live version is touched or the history loses it (F2); an agent that was never
published, with nothing to go back to, loses its only copy (F3)."""

from __future__ import annotations

from pathlib import Path

from ..saves import save_agent
from .test_agent_registry import _app, _ok  # pyright: ignore[reportPrivateUsage]


async def test_discarding_the_draft_leaves_only_the_live_version(tmp_path: Path) -> None:
    async with _app(str(tmp_path / "db.sqlite")) as c:
        made = _ok(await c.post("/v1/agents", json={"name": "Shipped", "role": "live"}), 201)
        aid = made["id"]
        assert _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 1}), 201)["status"] == "approved"
        drafted = _ok(await save_agent(c, aid, {"role": "edit not meant to keep"}))
        assert (drafted["version"], drafted["publishedVersion"]) == (2, 1), drafted

        discarded = await c.delete(f"/v1/agents/{aid}/draft")
        assert discarded.status_code < 300, discarded.text

        after = _ok(await c.get(f"/v1/agents/{aid}"))
        assert (after["version"], after["publishedVersion"], after["role"]) == (1, 1, "live"), after
        history = _ok(await c.get(f"/v1/agents/{aid}/versions"))
        assert [v["version"] for v in history] == [1], history


async def test_an_agent_that_was_never_published_keeps_its_only_copy(tmp_path: Path) -> None:
    async with _app(str(tmp_path / "db.sqlite")) as c:
        made = _ok(await c.post("/v1/agents", json={"name": "Never shipped", "role": "only copy"}), 201)
        aid = made["id"]
        _ok(await save_agent(c, aid, {"role": "still the only copy"}))

        refused = await c.delete(f"/v1/agents/{aid}/draft")
        assert refused.status_code == 409, refused.text

        kept = _ok(await c.get(f"/v1/agents/{aid}"))
        assert (kept["version"], kept["role"]) == (1, "still the only copy"), kept
