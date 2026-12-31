"""A person in one team queries another team's knowledge base by its id, in the same tenant, and is told no such base
exists. The query and search routes read a base by id with no cross-team case in test_team_isolation.py (which holds
get, documents, card and a document's detail, text and pieces); these fail if the Playground's query or the agents'
search returns the other team's passages."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

OPS, FRAUD = {"X-Team-Id": "team_ops"}, {"X-Team-Id": "team_fraud"}


async def _fraud_base(client: httpx.AsyncClient) -> dict[str, Any]:
    """A base team_fraud has written one page into, which its own team can query."""
    made = await client.post("/v1/knowledge-bases", json={"name": "Fraud", "owner": "b@x.com"}, headers=FRAUD)
    assert made.status_code == 201, made.text
    base = made.json()["data"]
    page = {"title": "Wire fees", "text": "## International wires\n\nAn international wire costs 30 dollars."}
    added = await client.post(f"/v1/knowledge-bases/{base['id']}/pages", json=page, headers=FRAUD)
    assert added.status_code == 201, added.text
    return base


async def test_another_teams_base_is_not_queried(client: httpx.AsyncClient) -> None:
    base = await _fraud_base(client)
    ask = {"question": "international wire fee"}
    mine = await client.post(f"/v1/knowledge-bases/{base['id']}/query", json=ask, headers=FRAUD)
    assert mine.status_code == 200 and mine.json()["data"]["citations"], mine.text
    theirs = await client.post(f"/v1/knowledge-bases/{base['id']}/query", json=ask, headers=OPS)
    assert theirs.status_code == 404, theirs.text


async def test_another_teams_base_is_not_searched(client: httpx.AsyncClient) -> None:
    """The search route agents-service and the Playground call: a base a person's team does not own is unknown to
    them, so its passages never come back."""
    base = await _fraud_base(client)
    ask = {"kbIds": [base["id"]], "question": "international wire fee"}
    mine = await client.post("/v1/knowledge-bases/search", json=ask, headers=FRAUD)
    assert mine.status_code == 200 and mine.json()["data"]["passages"], mine.text
    theirs = await client.post("/v1/knowledge-bases/search", json=ask, headers=OPS)
    assert theirs.status_code == 404, theirs.text


async def test_another_teams_source_is_refused_before_a_base_is_linked_to_it(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    """A base is given a source by its id, when the base is made or later. An id another team holds is unknown to the
    caller: both answer 404, and no link to that source is written, so the base never searches its documents."""
    made = await client.post("/v1/sources", json={"type": "push", "name": "Fraud notes"}, headers=FRAUD)
    assert made.status_code == 201, made.text
    theirs = made.json()["data"]["id"]
    mine = await client.post("/v1/knowledge-bases", json={"name": "Ops", "owner": "a@x.com"}, headers=OPS)
    assert mine.status_code == 201, mine.text
    attached = await client.post(
        f"/v1/knowledge-bases/{mine.json()['data']['id']}/sources", json={"sourceIds": [theirs]}, headers=OPS
    )
    new = {"name": "Ops with a source", "owner": "a@x.com", "sourceIds": [theirs]}
    created = await client.post("/v1/knowledge-bases", json=new, headers=OPS)
    async with engine.connect() as c:
        links = sa.text("SELECT count(*) FROM kb_base_sources WHERE tenant_id = :tenant AND source_id = :source")
        linked = (await c.execute(links, {"tenant": tenant, "source": theirs})).scalar_one()
    assert (attached.status_code, created.status_code, linked) == (404, 404, 0), (attached.text, created.text)


@pytest.mark.parametrize("asked", ["refresh", "retry-failed"])
async def test_refreshing_a_base_says_which_sources_it_skipped_and_why(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str, asked: str
) -> None:
    """A base's refresh answers the run of each source it synced and, beside them, each it did not, with the reason.
    A source the caller may not see is told by its id alone."""
    made: dict[str, str] = {}
    for name, head in (("Fees", OPS), ("Old rates", OPS), ("Fraud notes", FRAUD)):
        new = await client.post("/v1/sources", json={"type": "push", "name": name}, headers=head)
        made[name] = new.json()["data"]["id"]
    body = {"name": "Ops", "owner": "a@x.com", "sourceIds": [made["Fees"], made["Old rates"]]}
    kb = (await client.post("/v1/knowledge-bases", json=body, headers=OPS)).json()["data"]["id"]
    assert (await client.post(f"/v1/sources/{made['Old rates']}/pause", headers=OPS)).is_success
    async with engine.begin() as c:
        # A link from before such a link was refused.
        await c.execute(
            sa.text(
                "INSERT INTO kb_base_sources (tenant_id, team_id, kb_id, source_id) VALUES (:t, 'team_ops', :k, :s)"
            ),
            {"t": tenant, "k": kb, "s": made["Fraud notes"]},
        )
    answer = (await client.post(f"/v1/knowledge-bases/{kb}/{asked}", headers=OPS)).json()
    assert [r["sourceId"] for r in answer["data"]] == [made["Fees"]], answer
    assert sorted(answer["skipped"], key=lambda s: s["name"] or "") == [
        {"sourceId": made["Fraud notes"], "name": None, "reason": "You cannot see this source, so it was not synced."},
        {"sourceId": made["Old rates"], "name": "Old rates", "reason": "Old rates is paused; resume it to sync."},
    ], answer
