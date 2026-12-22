"""A person in one team queries another team's knowledge base by its id, in the same tenant, and is told no such base
exists. The query and search routes read a base by id with no cross-team case in test_team_isolation.py (which holds
get, documents, card and a document's detail, text and pieces); these fail if the Playground's query or the agents'
search returns the other team's passages."""

from __future__ import annotations

from typing import Any

import httpx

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
