"""A document's card by failure mode: a claim no piece states shown anyway, a document that failed or whose source
never approved AI steps given a card (and a model call), a card asked for again when nothing changed, and another
team's card read."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.ai import AiClient
from ops_kb.cards import shown_claims
from ops_kb.files import KnowledgeFiles
from ops_service_kit.http import JsonValue
from ops_service_kit.narrow import json_object

from .conftest import kb_client
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_likely_questions import FakeAi, finished, questions_on
from .test_sync import file_source, upload

CARD = {
    "type": "Wire handbook",
    "author": "Payments team",
    "date": "2026-11-02",
    "summary": "How outgoing wires are cut off, recalled and sent abroad.",
    "claims": [
        {
            "text": "Wires after four leave next day.",
            "quote": "after four in the afternoon leave on the next business day",
        },
        {"text": "Recalls take ten days.", "quote": "a recall can be completed in one hour"},
    ],
}


class CardAi(FakeAi):
    """The likely-questions fake, answering a card prompt with a card of two claims, the second quoting nothing."""

    def complete(self, prompt: str, *, alias: str, max_tokens: int) -> str:
        if not prompt.startswith("Document card."):
            return super().complete(prompt, alias=alias, max_tokens=max_tokens)
        self.calls += 1
        self.log.append("card")
        return json.dumps(CARD)


class Ai:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def __call__(self, tenant: str, run_id: str, ceiling: float) -> AiClient:
        return CardAi(self.asked, False, ceiling, 0.01)


@pytest.fixture
def ai() -> Ai:
    return Ai()


@pytest.fixture
async def client(engine: AsyncEngine, tenant: str, tmp_path: Path, ai: Ai) -> AsyncIterator[httpx.AsyncClient]:
    files = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=files, readings=LocalReadings(files), ai_clients=ai) as c:
        yield c


async def only_item(client: httpx.AsyncClient, src: dict[str, Any]) -> str:
    return data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]["id"]


async def test_a_claim_with_no_passage_is_never_shown(client: httpx.AsyncClient, ai: Ai) -> None:
    src = await file_source(client)
    await questions_on(client, src)
    approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    await finished(client, approved["rebuild"]["id"])
    card = data(await client.get(f"/v1/items/{await only_item(client, src)}/card"))
    assert card["status"] == "done" and card["summary"], card
    assert [c["text"] for c in card["claims"]] == ["Wires after four leave next day."], card["claims"]
    assert all(c["pieceId"] for c in card["claims"]), card["claims"]


async def test_a_failed_document_has_no_card_and_says_why(client: httpx.AsyncClient, ai: Ai) -> None:
    src = await file_source(client)
    data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": ["structure", "faq"]}}))
    await upload(client, src["id"], "broken.pdf", b"not a pdf at all")
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    card = data(await client.get(f"/v1/items/{await only_item(client, src)}/card"))
    assert card["status"] == "none" and "could not be read" in card["reason"], card
    assert "card" not in ai.asked, ai.asked


async def test_an_unapproved_source_makes_no_card_and_no_model_call(client: httpx.AsyncClient, ai: Ai) -> None:
    src = await file_source(client)
    await questions_on(client, src)  # the step is chosen and waits for the owner's approval
    card = data(await client.get(f"/v1/items/{await only_item(client, src)}/card"))
    assert card["status"] == "none" and "not approved" in card["reason"], card
    assert ai.asked == [], ai.asked


async def test_an_unchanged_resync_makes_no_card_call(client: httpx.AsyncClient, ai: Ai) -> None:
    src = await file_source(client)
    await questions_on(client, src)
    approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    await finished(client, approved["rebuild"]["id"])
    cards = ai.asked.count("card")
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    assert cards == 1 and ai.asked.count("card") == 1, ai.asked
    assert data(await client.get(f"/v1/items/{await only_item(client, src)}/card"))["status"] == "done"


def test_a_claim_is_shown_at_the_page_that_holds_its_quote_and_dropped_when_no_shown_paragraph_does() -> None:
    # One piece ran across the page break, so it carries page 1; the paragraph with the risk is on page 2.
    def claim(text: str, quote: str) -> JsonValue:
        return {"text": text, "pieceId": "chk_1", "page": 1, "quote": quote}

    claims = [
        claim("Refunds move in March.", "Refunds move to the event queue in March"),
        claim("The tool lags.", "Open risks: the tool lags a day"),
        claim("Dropped from the view.", "Header: confidential draft"),
    ]
    shown: list[tuple[int | None, str]] = [
        (1, "Decision: refunds move to the event queue in March."),
        (2, "Open risks:  the tool lags a day behind."),
    ]
    kept = [json_object(c) for c in shown_claims(claims, shown)]
    assert [(c["text"], c["page"]) for c in kept] == [("Refunds move in March.", 1), ("The tool lags.", 2)]
