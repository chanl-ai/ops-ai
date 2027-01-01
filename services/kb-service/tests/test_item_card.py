"""A document's card by failure mode: a claim no piece states shown anyway, a document that failed or whose source
never approved AI steps given a card (and a model call), and a card asked for again when nothing changed. Another
team's card is in test_team_isolation and test_kb_isolation."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import sqlalchemy as sa
from pydantic import HttpUrl
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.ai import AiClient, ModelsIngest, models_clients
from ops_kb.cards import shown_claims, write_card
from ops_kb.files import KnowledgeFiles
from ops_kb.store import knowledge as knowledge_store
from ops_kb.store.knowledge import KnowledgeStore, PieceWrite, kb_item_cards, kb_items
from ops_service_kit.http import JsonValue
from ops_service_kit.narrow import json_object
from ops_service_kit.settings import CardLimits, Endpoint
from ops_store.team_scope import acting_as

from .conftest import kb_client, sync_run
from .pdfs import DAMAGED_PDF, policy_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_likely_questions import SECTIONS, FakeAi, finished, questions_on
from .test_readings import read_event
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
        {"text": "Wires abroad need a SWIFT code.", "quote": "need the receiving bank's SWIFT code"},
    ],
}


class CardAi(FakeAi):
    """The likely-questions fake, answering a card prompt with a card of three claims, the second quoting nothing. The
    JSON comes inside a code fence, as gpt-4o-mini sends it though the prompt asks for JSON only."""

    fail_cards = False

    def complete(self, prompt: str, *, alias: str, max_tokens: int) -> str:
        if not prompt.startswith("Document card."):
            return super().complete(prompt, alias=alias, max_tokens=max_tokens)
        self.calls += 1
        self.log.append("card")
        return "no card here" if CardAi.fail_cards else f"```json\n{json.dumps(CARD, indent=2)}\n```"


class Ai:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def __call__(self, tenant: str, run_id: str, ceiling: float) -> AiClient:
        return CardAi(self.asked, False, ceiling, 0.01)


@pytest.fixture
def ai() -> Ai:
    CardAi.fail_cards = False
    return Ai()


@pytest.fixture
async def client(engine: AsyncEngine, tenant: str, tmp_path: Path, ai: Ai) -> AsyncIterator[httpx.AsyncClient]:
    files = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=files, readings=LocalReadings(files), ai_clients=ai) as c:
        yield c


async def only_item(client: httpx.AsyncClient, src: dict[str, Any]) -> str:
    return data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]["id"]


async def cards_on(client: httpx.AsyncClient, src: dict[str, Any]) -> None:
    """Likely questions and the document card chosen, both waiting for the owner's approval."""
    await questions_on(client, src)
    strategies = ["structure", "faq", "card"]
    data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": strategies}}))


async def test_a_claim_with_no_passage_is_never_shown(client: httpx.AsyncClient, ai: Ai, engine: AsyncEngine) -> None:
    src = await file_source(client)
    await cards_on(client, src)
    approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    await finished(client, approved["rebuild"]["id"])
    card = data(await client.get(f"/v1/items/{await only_item(client, src)}/card"))
    assert card["status"] == "done" and card["summary"], card
    # One section per page: a claim from the third page is shown at the third page.
    shown = [(c["text"], c["page"]) for c in card["claims"]]
    assert shown == [("Wires after four leave next day.", 1), ("Wires abroad need a SWIFT code.", 3)], shown
    assert all(c["pieceId"] for c in card["claims"]), card["claims"]
    # A stored claim the document view does not show stays hidden while a newer version cannot be read: the card
    # is checked against the file that answers.
    item = card["itemId"]
    stray = {**card["claims"][0], "text": "Recalls take ten days.", "quote": "a recall takes ten days"}
    async with engine.begin() as conn:
        cards = kb_item_cards
        stored = await conn.scalar(sa.select(cards.c.claims).where(cards.c.item_id == item))
        await conn.execute(sa.update(cards).where(cards.c.item_id == item).values(claims=[*(stored or []), stray]))
    await upload(client, src["id"], "wires.pdf", DAMAGED_PDF)
    await finished(client, data(await client.post(f"/v1/sources/{src['id']}/sync"))["id"])
    after = data(await client.get(f"/v1/items/{item}/card"))
    assert [(c["text"], c["page"]) for c in after["claims"]] == shown, after


async def test_a_failed_document_has_no_card_and_says_why(client: httpx.AsyncClient, ai: Ai) -> None:
    src = await file_source(client)
    data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": ["structure", "faq"]}}))
    await upload(client, src["id"], "broken.pdf", b"not a pdf at all")
    await sync_run(client, src["id"])
    card = data(await client.get(f"/v1/items/{await only_item(client, src)}/card"))
    assert (card["status"], card["reasonCode"]) == ("none", "unread"), card
    assert "card" not in ai.asked, ai.asked


async def test_an_unapproved_source_makes_no_card_and_no_model_call(client: httpx.AsyncClient, ai: Ai) -> None:
    src = await file_source(client)
    await cards_on(client, src)  # the steps are chosen and wait for the owner's approval
    card = data(await client.get(f"/v1/items/{await only_item(client, src)}/card"))
    assert (card["status"], card["reasonCode"]) == ("none", "not_approved"), card
    assert ai.asked == [], ai.asked


async def test_a_source_with_likely_questions_approved_and_the_card_off_makes_no_card_call(
    client: httpx.AsyncClient, ai: Ai
) -> None:
    src = await file_source(client)
    await questions_on(client, src)
    approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    await finished(client, approved["rebuild"]["id"])
    assert "card" not in ai.asked and ai.asked, ai.asked  # questions were asked, a card was not
    card = data(await client.get(f"/v1/items/{await only_item(client, src)}/card"))
    assert (card["status"], card["reasonCode"]) == ("none", "off"), card


async def test_an_unchanged_resync_makes_no_card_call(client: httpx.AsyncClient, ai: Ai) -> None:
    src = await file_source(client)
    await cards_on(client, src)
    approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    await finished(client, approved["rebuild"]["id"])
    cards = ai.asked.count("card")
    await sync_run(client, src["id"])
    assert cards == 1 and ai.asked.count("card") == 1, ai.asked
    assert data(await client.get(f"/v1/items/{await only_item(client, src)}/card"))["status"] == "done"


async def test_a_card_of_an_earlier_version_is_not_served_as_the_current_one(client: httpx.AsyncClient, ai: Ai) -> None:
    src = await file_source(client)
    await cards_on(client, src)
    approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    await finished(client, approved["rebuild"]["id"])
    item = await only_item(client, src)
    assert data(await client.get(f"/v1/items/{item}/card"))["status"] == "done"
    CardAi.fail_cards = True  # the second version's card cannot be written, so version 1's card is all the store holds
    await upload(client, src["id"], "wires.pdf", policy_pdf("Wire handbook", [*SECTIONS, ("Fees", "A wire costs 25.")]))
    run = await finished(client, (await sync_run(client, src["id"]))["id"])
    card = data(await client.get(f"/v1/items/{item}/card"))
    assert card["status"] == "none" and card["claims"] == [] and "this version" in card["reason"], card
    # The call was paid for, so the run says the card is missing and why.
    assert "Document cards not written, the model's answer could not be read: 1." in run["log"], run["log"]


async def test_a_new_version_with_the_same_text_keeps_its_card(
    client: httpx.AsyncClient, ai: Ai, engine: AsyncEngine
) -> None:
    src = await file_source(client)
    await cards_on(client, src)
    approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    await finished(client, approved["rebuild"]["id"])
    item = await only_item(client, src)
    # A version that changes no words (a re-exported file under new settings) describes the same document.
    async with engine.begin() as conn:
        await conn.execute(sa.update(kb_items).where(kb_items.c.id == item).values(version=kb_items.c.version + 1))
    card = data(await client.get(f"/v1/items/{item}/card"))
    assert card["status"] == "done" and card["claims"], card


async def test_a_claims_piece_is_still_live_after_a_new_version_keeps_that_piece(
    client: httpx.AsyncClient, ai: Ai, engine: AsyncEngine, tenant: str
) -> None:
    src = await file_source(client)
    await cards_on(client, src)
    approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    await finished(client, approved["rebuild"]["id"])
    item = await only_item(client, src)
    # A second version that leaves the wire cut-off piece as it was and adds one: the kept piece keeps its row.
    await upload(client, src["id"], "wires.pdf", policy_pdf("Wire handbook", [*SECTIONS, ("Fees", "A wire costs 25.")]))
    await finished(client, (await sync_run(client, src["id"]))["id"])
    card = data(await client.get(f"/v1/items/{item}/card"))
    with acting_as(DEV_TEAM):
        live = {c.id for c in await KnowledgeStore(engine).chunks(tenant, item)}
    assert card["status"] == "done" and card["claims"], card
    assert all(c["pieceId"] in live for c in card["claims"]), (card["claims"], live)


async def test_add_source_offers_the_card_and_a_new_source_waits_for_approval_before_writing_one(
    client: httpx.AsyncClient, ai: Ai
) -> None:
    kinds: list[dict[str, Any]] = data(await client.get("/v1/knowledge/source-kinds"))
    assert all("card" in k["defaults"]["ingest"]["strategies"] for k in kinds), kinds
    src = await file_source(client)
    ingest = data(await client.get(f"/v1/sources/{src['id']}"))["ingest"]
    assert "card" in ingest["strategies"] and ingest["approval"]["status"] == "pending", ingest
    await upload(client, src["id"], "wires.pdf", policy_pdf("Wire handbook", SECTIONS))
    assert "card" not in ai.asked, ai.asked


async def test_a_base_with_its_own_split_still_offers_the_card_to_its_new_sources(client: httpx.AsyncClient) -> None:
    body = {"name": "Rates", "owner": "maya@harborpine.example", "sourceDefaults": {"strategies": ["fixed"]}}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    new = {"type": "push", "name": "Rate feed", "kbIds": [kb["id"]]}
    src = data(await client.post("/v1/sources", json=new), 201)
    assert src["ingest"]["strategies"] == ["fixed", "card"], src["ingest"]
    chosen = {**new, "name": "Plain", "ingest": {"strategies": ["fixed"]}}
    named = data(await client.post("/v1/sources", json=chosen), 201)
    assert named["ingest"]["strategies"] == ["fixed"], named["ingest"]


async def test_a_rebuild_of_unchanged_content_does_not_pay_for_the_card_again(
    client: httpx.AsyncClient, ai: Ai
) -> None:
    src = await file_source(client)
    await cards_on(client, src)
    approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    await finished(client, approved["rebuild"]["id"])
    assert ai.asked.count("card") == 1, ai.asked
    # A cleaning change that changes nothing in this document rebuilds it to the same pieces. A new source starts
    # with page furniture removed, so the change is to keep it.
    changed = data(await client.patch(f"/v1/sources/{src['id']}", json={"cleaning": {"furniture": False}}))
    assert changed["rebuild"], changed
    await finished(client, changed["rebuild"]["id"])
    assert ai.asked.count("card") == 1, ai.asked


async def test_approving_the_card_step_on_a_source_with_questions_approved_writes_the_card(
    client: httpx.AsyncClient, ai: Ai
) -> None:
    src = await file_source(client)
    await questions_on(client, src)
    first = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    await finished(client, first["rebuild"]["id"])
    assert "card" not in ai.asked and ai.asked, ai.asked  # the questions are approved and indexed, no card yet
    strategies = ["structure", "faq", "card"]
    data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": strategies}}))
    approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
    assert approved["rebuild"] is not None, approved  # the settings key ignores the card, so nothing is rebuilt
    await finished(client, approved["rebuild"]["id"])
    assert ai.asked.count("card") == 1, ai.asked
    card = data(await client.get(f"/v1/items/{await only_item(client, src)}/card"))
    assert card["status"] == "done" and card["summary"], card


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


def test_a_quote_survives_curly_marks_ligatures_and_a_split_between_two_blocks() -> None:
    def claim(quote: str) -> JsonValue:
        return {"text": "A claim.", "pieceId": "chk_1", "page": 1, "quote": quote}

    claims = [
        claim('The model\'s e-commerce "fee" is waived'),
        claim("the office coordinates the e\ufb03cient review"),
        claim("refunds are paid within 14 days of the return"),
        claim("never in the view"),
    ]
    shown: list[tuple[int | None, str]] = [
        (1, "The model\u2019s e\u2011commerce \u201cfee\u201d is waived."),
        (1, "The office coordinates the efficient review."),
        (2, "Refunds are paid within"),
        (2, "14 days of the return."),
    ]
    kept = [json_object(c) for c in shown_claims(claims, shown)]
    assert [c["page"] for c in kept] == [1, 1, 2], kept


class _Asked:
    """An AI client that records the prompt and token room it is given and answers one card with two claims, by the
    author and date it is given."""

    calls = input_tokens = output_tokens = 0

    def __init__(self, author: str = "", date: str = "") -> None:
        self.prompts: list[tuple[str, int]] = []
        self.author, self.date = author, date

    def complete(self, prompt: str, *, alias: str, max_tokens: int) -> str:
        self.prompts.append((prompt, max_tokens))
        quote = {"text": "Wires cost 45.", "quote": "piece zero says wires cost 45"}
        card = {"type": "Fees", "author": self.author, "date": self.date, "summary": "Fees.", "claims": [quote, quote]}
        return json.dumps(card)


def _piece(n: int, text: str | None = None) -> PieceWrite:
    return PieceWrite(
        tenant_id="t",
        id=f"chk_{n}",
        item_id="i",
        version=1,
        position=n,
        title="Fees",
        section=f"S{n}",
        page=1,
        page_end=None,
        tokens=8,
        text=text or f"piece {['zero', 'one'][n]} says wires cost 45",
        metadata=None,
        units=[],
    )


def test_a_card_keeps_an_author_and_date_only_when_the_document_states_them() -> None:
    stated = [_piece(0), _piece(1, "Prepared by Dana Ruiz, Treasury. Issued March 3, 2026.")]
    kept = write_card(_Asked("Dana Ruiz", "March 3, 2026"), "Fees", stated, alias="m")
    made_up = write_card(_Asked("Lee Park", "2026-03-03"), "Fees", stated, alias="m")
    assert (kept.author, kept.date) == ("Dana Ruiz", "March 3, 2026"), kept
    assert (made_up.author, made_up.date) == ("", ""), made_up


def test_the_card_limits_come_from_the_settings_not_the_code() -> None:
    ai = _Asked()
    card = write_card(
        ai, "Fees", [_piece(0), _piece(1)], alias="m", limits=CardLimits(pieces=1, claims=1, max_tokens=700)
    )
    prompt, room = ai.prompts[0]
    assert "piece zero" in prompt and "piece one" not in prompt and room == 700, ai.prompts
    assert len(card.claims) == 1, card


def test_a_card_never_holds_a_character_the_database_refuses() -> None:
    card = write_card(
        _Asked("Dana\x00 Ruiz\ud800"), "Fees", [_piece(0, "Dana Ruiz: piece zero says wires cost 45")], alias="m"
    )
    assert card.author == "Dana Ruiz", card


async def test_a_card_call_is_billed_under_its_own_step_on_the_sync_s_run(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """models-service records each call's step, so card spend shows apart from likely questions; both stay on the
    rebuild's run and its ceiling. Driven through the service on the real models client, faked at HTTP."""
    sent: list[tuple[str, bool, str]] = []
    words = CardAi([], False, 5.0, 0.01)

    def answer(r: httpx.Request) -> httpx.Response:
        prompt = str(json.loads(r.content)["messages"][0]["content"])
        sent.append((r.headers["X-Step-Id"], prompt.startswith("Document card."), r.headers["X-Run-Id"]))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": words.complete(prompt, alias="m", max_tokens=9)}}]}
        )

    files = KnowledgeFiles(tmp_path)
    clients = _models_on(answer)
    async with kb_client(engine, tenant, files=files, readings=LocalReadings(files), ai_clients=clients) as client:
        src = await file_source(client)
        await cards_on(client, src)
        approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
        rebuild = await finished(client, approved["rebuild"]["id"])
    assert {(step, card) for step, card, _ in sent} == {("kb:questions", False), ("kb:card", True)}, sent
    assert len({run for _, _, run in sent}) == 1, sent
    # The run says how many calls each step made, so a card's calls are read apart from likely questions.
    by_step = {k: v for k, v in rebuild["counts"].items() if k.startswith("modelCalls.")}
    assert by_step == {"modelCalls.card": 1, "modelCalls.questions": len(SECTIONS)}, rebuild["counts"]


def _models_on(answer: Any) -> Any:
    """The real models client per run, its HTTP answered by `answer`."""
    make = models_clients(Endpoint(url=HttpUrl("http://models")), "mk")

    def clients(tenant: str, run_id: str, ceiling: float) -> AiClient:
        run = make(tenant, run_id, ceiling)
        cast(ModelsIngest, run).inner.http = httpx.Client(
            base_url="http://models", transport=httpx.MockTransport(answer)
        )
        return run

    return clients


@pytest.mark.parametrize("card", ["written", "missed"])
async def test_a_card_asked_for_when_a_late_reading_ends_shows_on_the_run_that_left_it_reading(
    engine: AsyncEngine, tenant: str, tmp_path: Path, card: str
) -> None:
    """A reading that ends after its sync asks for the card in a run of its own, which nobody sees: the card's call,
    and why there is no card, must show on the run that left the document reading."""
    words, late = CardAi([], False, 5.0, 0.01), False

    def answer(r: httpx.Request) -> httpx.Response:
        prompt = str(json.loads(r.content)["messages"][0]["content"])
        reply = words.complete(prompt, alias="m", max_tokens=9)
        if late and card == "missed" and prompt.startswith("Document card."):
            reply = "no card here"
        return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})

    files = KnowledgeFiles(tmp_path)
    readings = LocalReadings(files)
    async with kb_client(engine, tenant, files=files, readings=readings, ai_clients=_models_on(answer)) as client:
        src = await file_source(client)
        await cards_on(client, src)
        approved = data(await client.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
        await finished(client, approved["rebuild"]["id"])
        before = set(data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"])
        changed = [*SECTIONS[:2], ("International wires", "Wires abroad now also need the purpose of the payment.")]
        await upload(client, src["id"], "wires.pdf", policy_pdf("Wire handbook", changed))
        (fid,) = set(data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"]) - before
        readings.pending[fid] = 1
        run = await sync_run(client, src["id"])
        late = True
        event = {"name": "reading.finished", "key": f"reading.finished:{fid}", "teamId": DEV_TEAM}
        done = await read_event(client, engine, tenant, {**event, "payload": {"fileId": fid}})
        after = data(await client.get(f"/v1/sync-runs/{run['id']}"))
    assert run["counts"].get("reading") == 1 and done == 1, (run["counts"], done)
    assert after["counts"].get("modelCalls.card") == 1, after["counts"]
    said = [line for line in after["log"] if "cards not written" in line]
    assert len(said) == (card == "missed"), after["log"]
    assert all("Wire handbook" in line and "could not be read" in line for line in said), said


async def test_a_late_reading_s_spend_on_a_run_still_running_survives_the_run_s_own_writes(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """A reading can end while the run that left it reading is still going: that run then writes its progress and
    its end from its own counts, which never saw the late spend."""
    files = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=files, readings=LocalReadings(files)) as client:
        src = await file_source(client)
    store, opened = KnowledgeStore(engine), {"total": 2, "checked": 0, "rebuilt": 0, "reading": 0, "failed": 0}
    with acting_as(DEV_TEAM):
        run = await store.add_run(
            {
                "tenant_id": tenant,
                "id": "run_late_spend",
                "source_id": src["id"],
                "trigger": "settings",
                "started_at": datetime.now(UTC),
                "duration_sec": 0.0,
                "status": "running",
                "counts": opened,
                "errors": [],
                "log": [],
                "started_by": "dev@ops.ai",
            }
        )
        said = ["Wire handbook, read later: no card."]
        await store.add_to_run(tenant, src["id"], run["id"], {"modelCalls": 1, "modelCalls.card": 1}, log=said)
        await store.update_run(tenant, run["id"], {"counts": {**opened, "checked": 1, "rebuilt": 1}})
        own = {**opened, "checked": 2, "rebuilt": 2, "modelCalls": 3, "modelCalls.questions": 3}
        await store.update_run(tenant, run["id"], {"status": "success", "counts": own, "log": ["Kept cards: 1."]})
        (ended,) = await store.runs(tenant, run_id=run["id"])
    assert ended.counts.get("modelCalls") == 4 and ended.counts.get("modelCalls.card") == 1, ended.counts
    assert ended.log == ["Kept cards: 1.", *said], ended.log


async def test_a_late_reading_s_spend_added_while_the_run_writes_its_progress_survives(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run's progress write reads the late spend held on the row, then writes the counts whole: spend added
    between that read and the write would be dropped unless the add waits for the write."""
    files = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=files, readings=LocalReadings(files)) as client:
        src = await file_source(client)
    store, opened = KnowledgeStore(engine), {"total": 2, "checked": 0, "rebuilt": 0, "reading": 0, "failed": 0}
    read, go = asyncio.Event(), asyncio.Event()
    late_spend = vars(knowledge_store)["_late_spend"]

    async def paused(*args: Any) -> dict[str, int]:
        found = await late_spend(*args)
        read.set()
        await go.wait()
        return found

    monkeypatch.setattr("ops_kb.store.knowledge._late_spend", paused)
    with acting_as(DEV_TEAM):
        run = await store.add_run(
            {
                "tenant_id": tenant,
                "id": "run_late_spend_race",
                "source_id": src["id"],
                "trigger": "settings",
                "started_at": datetime.now(UTC),
                "duration_sec": 0.0,
                "status": "running",
                "counts": opened,
                "errors": [],
                "log": [],
                "started_by": "dev@ops.ai",
            }
        )
        progress = asyncio.create_task(store.update_run(tenant, run["id"], {"counts": {**opened, "checked": 1}}))
        await asyncio.wait_for(read.wait(), 10)
        late = asyncio.create_task(store.add_to_run(tenant, src["id"], run["id"], {"modelCalls.card": 1}))
        await asyncio.sleep(0.3)
        go.set()
        await asyncio.wait_for(asyncio.gather(progress, late), 10)
        (now,) = await store.runs(tenant, run_id=run["id"])
    assert now.counts.get("modelCalls.card") == 1 and now.counts.get("checked") == 1, now.counts
