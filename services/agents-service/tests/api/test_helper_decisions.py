"""What the asking chat keeps of a decision on a helper agent's step, through the real routes: Human Tasks opens and
lists it, also for a record stored with no view of its step; the same answer sent again is answered to someone who may
give it and refused to anyone else; "Allow for this chat" is kept."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
import sqlalchemy as sa

from ops_agents.activities.tool_directory import CatalogTools, OperationRef
from ops_agents.api.runs import config, pending, resolve
from ops_agents.store.graphs import TOOLS_ALLOWED
from ops_agents.store.reviews import review_decisions
from ops_agents.store.tenancy import tenant_scope
from ops_contracts import chain
from tests.api.test_action_roles import ADMIN, REVIEWER, VIEWER
from tests.api.test_team_default_agent import (
    URL,
    Stack,
    ask,
    grant,
    say,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
    start,
)
from tests.engine.test_lifecycle_rights import TENANT
from tests.engine.test_lifecycle_rights import person as platform_person

HOLD = "Place a 24-hour hold on wire W-88213"
_CATALOG_OPERATIONS = CatalogTools.operations


async def _asks_first(self: CatalogTools) -> list[OperationRef]:
    """The hold as tools-service answers it for a team whose app asks the person in chat before it changes."""
    return [
        dataclasses.replace(o, requires_approval=True, module_id="mod_wires") if o.name == "place_wire_hold" else o
        for o in await _CATALOG_OPERATIONS(self)
    ]


async def _paused(stack: Stack, monkeypatch: pytest.MonkeyPatch, depth: int) -> str:  # noqa: F811
    """A chat whose turn waits on the hold of a helper (`depth` 1) or of a helper's helper (2)."""
    c, _ = stack
    assert (await c.put(URL, json={"agentId": "ag_branch"}, headers=ADMIN)).status_code == 200
    question = ask("ag_fraud", HOLD)
    if depth == 2:
        monkeypatch.setattr(chain, "MAX_DEPTH", 2)
        await grant(c, "ag_dispute", "ag_fraud")
        await grant(c, "ag_branch", "ag_dispute")
        question = ask("ag_dispute", question)
    thread = str((await start(c, VIEWER))["id"])
    await say(c, thread, question, VIEWER)
    return thread


async def _waits(stack: Stack, thread: str) -> bool:  # noqa: F811
    _, graph = await resolve(stack[1], thread)
    return bool(pending(await graph.aget_state(config(thread))))


async def _send(stack: Stack, who: dict[str, str], thread: str, **body: Any) -> Any:  # noqa: F811
    c, _ = stack
    up = await c.post("/v1/auth/step-up", json={"password": "northfield-demo"}, headers=who)
    body["stepUpToken"] = up.json()["data"]["token"] if up.status_code == 200 else None
    return await c.post(f"/reviews/{thread}/decision", json=body, headers=who)


async def _listed(stack: Stack, view: str) -> list[str]:  # noqa: F811
    r = await stack[0].get("/reviews", params={"view": view}, headers=REVIEWER)
    assert r.status_code == 200, r.text
    return [str(row["id"]) for row in r.json()["data"]["data"]]


@pytest.mark.parametrize("depth", [1, 2])
async def test_human_tasks_opens_after_a_helpers_approval(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    depth: int,
) -> None:
    thread = await _paused(stack, monkeypatch, depth)
    sent = await _send(stack, REVIEWER, thread, decision="approved")
    assert sent.status_code == 200, sent.text
    assert not await _waits(stack, thread)
    assert thread in await _listed(stack, "resolved")
    one = await stack[0].get(f"/reviews/{thread}", headers=REVIEWER)
    assert one.status_code == 200 and one.json()["data"]["status"] == "approved", one.text

    # The same list over a record stored with no view of its step.
    rt = stack[1]
    bare = {"resume": {"decision": "approved"}, "helperThreadId": "th_helper", "helperApprovalId": "a" * 32}
    with tenant_scope(TENANT):
        async with rt.db.begin() as c:
            where = review_decisions.c.thread_id == thread
            await c.execute(sa.update(review_decisions).where(where).values(review=bare))
    await _listed(stack, "resolved")
    await _listed(stack, "all")
    one = await stack[0].get(f"/reviews/{thread}", headers=REVIEWER)
    assert one.status_code == 200 and one.json()["data"]["id"] == thread, one.text


@pytest.mark.parametrize("decision", ["approved", "rejected"])
@pytest.mark.parametrize("depth", [1, 2])
async def test_a_helpers_approval_sent_again_is_answered_by_who_may_decide(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    depth: int,
    decision: str,
) -> None:
    thread = await _paused(stack, monkeypatch, depth)
    first = await _send(stack, REVIEWER, thread, decision=decision)
    assert first.status_code == 200, first.text
    assert not await _waits(stack, thread)
    for who in (REVIEWER, ADMIN):
        again = await _send(stack, who, thread, decision=decision)
        assert again.status_code == 200 and again.json()["data"]["status"] == decision, again.text
    refused = await _send(stack, VIEWER, thread, decision=decision)
    assert refused.status_code == 403, refused.text
    # An approval sent again needs sight of what it sent, as the first does; a rejection does not.
    unseeing = platform_person("noor", "team_ops", "reviewer", unticked=(("agents", "view"),))
    again = await _send(stack, unseeing, thread, decision=decision)
    assert again.status_code == (403 if decision == "approved" else 200), again.text
    assert ("needs sight" in again.text) is (decision == "approved"), again.text


@pytest.mark.parametrize("decision", ["approved", "rejected"])
@pytest.mark.parametrize("depth", [1, 2])
async def test_a_helpers_question_sent_again_is_answered_to_the_person_asked(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    depth: int,
    decision: str,
) -> None:
    monkeypatch.setattr(CatalogTools, "operations", _asks_first)
    thread = await _paused(stack, monkeypatch, depth)
    first = await _send(stack, VIEWER, thread, decision=decision)
    assert first.status_code == 200, first.text
    assert not await _waits(stack, thread)
    again = await _send(stack, VIEWER, thread, decision=decision, forChat=True)
    assert again.status_code == 200 and again.json()["data"]["status"] == decision, again.text
    for who in (REVIEWER, ADMIN):
        refused = await _send(stack, who, thread, decision=decision)
        assert refused.status_code == 403, refused.text
    rt = stack[1]
    assert rt.graph_store is not None
    with tenant_scope(TENANT):
        row = await rt.graph_store.thread_row(thread)
    assert row is not None
    kept = row.meta_object().get(TOOLS_ALLOWED)
    assert kept == (["place_wire_hold"] if decision == "approved" else None), kept
