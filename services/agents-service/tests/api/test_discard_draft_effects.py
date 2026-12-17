"""What discarding an agent's draft removes and what it leaves, by failure mode: the dropped version's row stays so the
next save collides with it (F1); a discard goes through with no draft, or while a review of the draft is open (F2,
F3); a decided request on the draft is erased with it, losing the review history (F4); the dropped version's eval
runs stay and show against the next draft saved under the same number (F5); the decided request kept from the dropped
draft counts against the next draft saved under that number, so its second save opens a new version instead of
rewriting it (F6); the same kept request marks the next draft rejected in the versions list, and a review opened on it
still reads rejected instead of in review (F7)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from httpx import AsyncClient

from ..saves import save_agent
from .test_agent_registry import _app, _ok  # pyright: ignore[reportPrivateUsage]
from .test_assurance import _EveryChangeWaits, _runtime  # pyright: ignore[reportPrivateUsage]

KIM = {"X-Dev-User": "kim@harborpine.example"}
CASE = {"name": "greets", "input": "Hello", "checks": [{"type": "reply_contains", "text": "could not find"}]}


@asynccontextmanager
async def _reviewed_app(tmp_path: Path) -> AsyncGenerator[AsyncClient]:
    """Every publish waits for a second person, so a request stays open until Kim decides it."""
    async with _app(
        str(tmp_path / "db.sqlite"), registry_auto_approve=False, dev_policies={"requesterMayDecide": False}
    ) as c:
        # Without this a change after the first publish is approved on the spot and no request is left to decide.
        _runtime(c).policies = _EveryChangeWaits()
        yield c


async def _live_agent(c: AsyncClient) -> str:
    """An agent whose version 1 is live."""
    aid = _ok(await c.post("/v1/agents", json={"name": "Shipped", "role": "live"}), 201)["id"]
    rid = _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 1, "note": "go"}), 201)["id"]
    _ok(await c.post(f"/v1/publish-requests/{rid}/decision", json={"decision": "approved"}, headers=KIM))
    return str(aid)


async def _draft(c: AsyncClient, aid: str, role: str) -> None:
    assert _ok(await save_agent(c, aid, {"role": role}))["version"] == 2


async def test_a_save_after_a_discard_takes_version_two_again(tmp_path: Path) -> None:
    async with _reviewed_app(tmp_path) as c:
        aid = await _live_agent(c)
        await _draft(c, aid, "first draft")
        assert (await c.delete(f"/v1/agents/{aid}/draft")).status_code < 300

        again = _ok(await save_agent(c, aid, {"role": "second draft"}))
        assert (again["version"], again["role"]) == (2, "second draft"), again
        history = _ok(await c.get(f"/v1/agents/{aid}/versions"))
        assert [v["version"] for v in history] == [2, 1], history


async def test_discarding_with_no_draft_is_refused(tmp_path: Path) -> None:
    async with _reviewed_app(tmp_path) as c:
        aid = await _live_agent(c)

        refused = await c.delete(f"/v1/agents/{aid}/draft")
        assert (refused.status_code, refused.json()["error"]["code"]) == (409, "no_draft"), refused.text


async def test_discarding_while_a_review_of_the_draft_is_open_is_refused_and_keeps_the_draft(tmp_path: Path) -> None:
    async with _reviewed_app(tmp_path) as c:
        aid = await _live_agent(c)
        await _draft(c, aid, "under review")
        rid = _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 2, "note": "go"}), 201)["id"]

        refused = await c.delete(f"/v1/agents/{aid}/draft")
        assert (refused.status_code, refused.json()["error"]["code"]) == (409, "review_open"), refused.text
        kept = _ok(await c.get(f"/v1/agents/{aid}"))
        assert (kept["version"], kept["role"]) == (2, "under review"), kept
        assert _ok(await c.get(f"/v1/publish-requests/{rid}"))["status"] == "pending"


async def test_a_decided_request_on_the_discarded_draft_stays_in_the_history(tmp_path: Path) -> None:
    async with _reviewed_app(tmp_path) as c:
        aid = await _live_agent(c)
        await _draft(c, aid, "turned down")
        rid = _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 2, "note": "go"}), 201)["id"]
        body = {"decision": "rejected", "reason": "Needs a fraud check"}
        _ok(await c.post(f"/v1/publish-requests/{rid}/decision", json=body, headers=KIM))

        assert (await c.delete(f"/v1/agents/{aid}/draft")).status_code < 300

        kept = await c.get(f"/v1/publish-requests/{rid}")
        assert kept.status_code == 200, kept.text
        assert (kept.json()["data"]["status"], kept.json()["data"]["decisionReason"]) == ("rejected", body["reason"])


async def test_the_discarded_drafts_eval_runs_do_not_show_against_the_next_draft(tmp_path: Path) -> None:
    async with _reviewed_app(tmp_path) as c:
        aid = await _live_agent(c)
        _ok(await c.put(f"/v1/agents/{aid}/eval-cases", json={"cases": [CASE]}))
        await _draft(c, aid, "evaluated")
        ran = _ok(await c.post(f"/v1/agents/{aid}/eval-runs"))
        assert ran["version"] == 2, ran

        assert (await c.delete(f"/v1/agents/{aid}/draft")).status_code < 300
        await _draft(c, aid, "next draft")

        runs: Any = _ok(await c.get(f"/v1/agents/{aid}/eval-runs"))
        assert [r["version"] for r in runs["data"]] == [], runs


async def test_the_next_draft_is_rewritten_in_place_not_moved_on_by_the_discarded_drafts_rejected_request(
    tmp_path: Path,
) -> None:
    async with _reviewed_app(tmp_path) as c:
        aid = await _live_agent(c)
        await _draft(c, aid, "turned down")
        rid = _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 2, "note": "go"}), 201)["id"]
        body = {"decision": "rejected", "reason": "Needs a fraud check"}
        _ok(await c.post(f"/v1/publish-requests/{rid}/decision", json=body, headers=KIM))
        assert (await c.delete(f"/v1/agents/{aid}/draft")).status_code < 300

        assert _ok(await save_agent(c, aid, {"role": "next draft"}))["version"] == 2
        again = _ok(await save_agent(c, aid, {"role": "next draft, edited"}))

        assert (again["version"], again["role"]) == (2, "next draft, edited"), again
        history = _ok(await c.get(f"/v1/agents/{aid}/versions"))
        assert [v["version"] for v in history] == [2, 1], history


async def _state_of(c: AsyncClient, aid: str, version: int) -> str:
    history = _ok(await c.get(f"/v1/agents/{aid}/versions"))
    return str(next(v["state"] for v in history if v["version"] == version))


async def test_the_next_draft_reads_as_a_draft_then_in_review_not_rejected_by_the_discarded_drafts_request(
    tmp_path: Path,
) -> None:
    async with _reviewed_app(tmp_path) as c:
        aid = await _live_agent(c)
        await _draft(c, aid, "turned down")
        rid = _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 2, "note": "go"}), 201)["id"]
        body = {"decision": "rejected", "reason": "Needs a fraud check"}
        _ok(await c.post(f"/v1/publish-requests/{rid}/decision", json=body, headers=KIM))
        assert (await c.delete(f"/v1/agents/{aid}/draft")).status_code < 300

        assert _ok(await save_agent(c, aid, {"role": "next draft"}))["version"] == 2
        assert await _state_of(c, aid, 2) == "draft"

        _ok(await c.post(f"/v1/agents/{aid}/publish-requests", json={"version": 2, "note": "again"}), 201)
        assert await _state_of(c, aid, 2) == "in_review"
