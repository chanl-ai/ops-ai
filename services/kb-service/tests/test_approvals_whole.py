"""A bulk approval by failure mode: one that stops at a change already decided and leaves the pairs before it out of
search, and one sent again that decides or refreshes twice."""

from __future__ import annotations

import asyncio
import contextvars
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.store.knowledge import KnowledgeStore

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_faq_drafts import ai as ai  # noqa: PLC0414 - the fixture
from .test_faq_drafts import client as client  # noqa: PLC0414 - the fixture
from .test_faq_drafts import drafted, queue, search

DECIDE = "/v1/knowledge-changes/decide"


async def decide(client: httpx.AsyncClient, ids: list[str], decision: str) -> int:
    """The answer's status; an error the service did not answer is its 500."""
    try:
        return (await client.post(DECIDE, json={"ids": ids, "decision": decision})).status_code
    except Exception:
        return 500


async def status_of(client: httpx.AsyncClient, change_id: str) -> str:
    return data(await client.get(f"/v1/knowledge-changes/{change_id}"))["status"]


@pytest.mark.parametrize("other", ["decided before the call", "decided during the call"])
async def test_a_pair_approved_beside_one_already_decided_is_searchable(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    """Two pairs approved in one call, the second rejected by another decision before the call or part-way through it:
    the rejection stands, the first pair, once it reads approved, is found by search, and the answer names both."""
    _, kb = await drafted(client)
    waiting = {d["faq"]["question"]: d["id"] for d in await queue(client)}
    recall, cutoff = waiting["glimmerword what about recalls?"], waiting["glimmerword what about cut-off?"]
    plain, rejected = KnowledgeStore.update_change, list[int]()

    async def update_change(self: KnowledgeStore, tenant_id: str, change_id: str, values: Any) -> Any:
        if not rejected and change_id == recall:
            rejected.append(0)
            # Another caller's request: its own context, so it shares no transaction with the approval.
            other_call = asyncio.create_task(decide(client, [cutoff], "reject"), context=contextvars.Context())
            rejected[0] = await other_call
        return await plain(self, tenant_id, change_id, values)

    if other == "decided before the call":
        rejected.append(await decide(client, [cutoff], "reject"))
    else:
        monkeypatch.setattr(KnowledgeStore, "update_change", update_change)
    answer = await client.post(DECIDE, json={"ids": [recall, cutoff], "decision": "approve"})
    monkeypatch.undo()
    statuses = (await status_of(client, recall), await status_of(client, cutoff))
    assert (rejected, statuses) == ([200], ("approved", "rejected")), (rejected, statuses)
    found = [p["section"] for p in await search(client, kb["id"], "glimmerword recalls") if p["matched"] == "faq"]
    assert [s.split(" > ")[-1] for s in found] == ["Recalls"], f"sections the approved pair is found in: {found}"
    error = answer.json()["error"]
    assert (answer.status_code, error["code"]) == (409, "some_not_decided"), answer.text
    [refused] = error["details"]["refused"]
    assert error["details"]["decided"] == [recall], error
    assert (refused["id"], refused["code"], bool(refused["message"])) == (cutoff, "draft_decided", True), error


async def test_a_decision_sent_again_writes_nothing_and_leaves_the_first_as_it_was(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bulk approval that refused one of two pairs is sent again by another person, whole and then with the approved
    pair alone: the pair counts as decided both times, who approved it, when and why stay the first's, and no pair is
    made searchable a second time."""
    await drafted(client)
    recall, cutoff = [d["id"] for d in sorted(await queue(client), key=lambda d: d["faq"]["question"], reverse=True)]
    assert await decide(client, [cutoff], "reject") == 200
    both = {"ids": [recall, cutoff], "decision": "approve"}
    assert (await client.post(DECIDE, json={**both, "reason": "Checked."})).status_code == 409
    first = data(await client.get(f"/v1/knowledge-changes/{recall}"))
    assert (first["status"], first["decisionReason"]) == ("approved", "Checked."), first
    plain, refreshed = KnowledgeStore.replace_faq_units, list[str]()

    async def replace_faq_units(self: KnowledgeStore, tenant_id: str, item_id: str, units: Any) -> None:
        refreshed.append(item_id)
        await plain(self, tenant_id, item_id, units)

    monkeypatch.setattr(KnowledgeStore, "replace_faq_units", replace_faq_units)
    async with kb_client(engine, tenant, "vera@harborpine.example") as vera:
        again = await vera.post(DECIDE, json={**both, "reason": "Again."})
        alone = await vera.post(DECIDE, json={"ids": [recall], "decision": "approve", "reason": "Again."})
    assert (again.status_code, alone.status_code) == (409, 200), (again.text, alone.text)
    assert again.json()["error"]["details"]["decided"] == [recall], again.text
    assert data(await client.get(f"/v1/knowledge-changes/{recall}")) == first
    assert refreshed == [], f"documents whose pairs were written again: {refreshed}"
