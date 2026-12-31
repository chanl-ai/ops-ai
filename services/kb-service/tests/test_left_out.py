"""What a query says of the chunks that matched and are not in its reply (`leftOut`), by failure mode: a chunk named
with the wrong reason, twice, or beside the same chunk returned; near misses that are not the nearest, or that come
before a better match; a model asked again to explain a reply; a list that grows with the base; a document the asker's
search does not cover named to them; and the list sent with a search or an answer, whose callers do not read it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.files import KnowledgeFiles
from ops_kb.store.vectors import PgVectorStore
from ops_store import isolation

from .conftest import kb_client, sync_run
from .pdfs import policy_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]
from .test_rerank_and_rewrite import FakeQuery
from .test_search_filters import base, pushed
from .test_sync import file_source, upload
from .vectors_fake import ConceptEmbedder

pytestmark = pytest.mark.usefixtures("sections_apart")

# Six words the keyword lane reads; each text below holds the number of them that names it, a sixth of the score each.
ASK = "outgoing domestic wire transfer fee limit"
SIX = "The outgoing domestic wire transfer fee follows the daily limit."
FIVE = "The outgoing domestic wire transfer fee is 25 dollars."
FOUR = "An outgoing domestic wire transfer leaves before five."
THREE = "A domestic wire transfer is recalled at the branch."
TWO = "A wire transfer needs a signed form."
KEYWORD = {"searchMode": "keyword", "rerank": False}
# Every page above comes back under these.
WIDE = {"limit": 20, "chunksPerDocument": 5, "threshold": 0.1}


async def page(client: httpx.AsyncClient, kb_id: str, title: str, text: str) -> None:
    body = {"title": title, "text": text}
    data(await client.post(f"/v1/knowledge-bases/{kb_id}/pages", json=body), 201)


async def query(client: httpx.AsyncClient, kb_id: str, question: str = ASK, **asked: Any) -> dict[str, Any]:
    return data(await client.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question, **asked}))


def returned(reply: dict[str, Any]) -> list[str]:
    return [c["documentTitle"] for c in reply["chunks"]]


def left_out(reply: dict[str, Any]) -> list[dict[str, Any]]:
    """The reply's `leftOut`, once no chunk is in it twice or also returned, and only a near miss names a floor."""
    entries: list[dict[str, Any]] = reply["leftOut"]
    places = [(c["documentId"], c["location"]) for c in reply["chunks"]]
    places += [(e["itemId"], e["location"]) for e in entries]
    assert len(set(places)) == len(places), f"a chunk is named twice: {places}"
    assert all(("floor" in e) == (e["reason"] == "below_floor") for e in entries), entries
    return entries


def reasons(reply: dict[str, Any]) -> list[tuple[str, str]]:
    return [(e["title"], e["reason"]) for e in left_out(reply)]


async def test_each_chunk_left_out_is_named_as_it_would_be_returned_with_its_reason(client: httpx.AsyncClient) -> None:
    source = await file_source(client)
    settings = {**KEYWORD, "threshold": 0.45, "chunksPerDocument": 1, "chunkLimit": 2}
    kb = await base(client, "Payments", settings)
    data(await client.post(f"/v1/knowledge-bases/{kb}/sources", json={"sourceIds": [source["id"]]}))
    await upload(client, source["id"], "recalls.pdf", policy_pdf("Recalls", [("1 Recalls", THREE)]))
    await sync_run(client, source["id"])
    await page(client, kb, "Daily cap", f"## Rule\n\n{SIX}\n\n## Price\n\n{FIVE}")
    await page(client, kb, "Sending", f"## Hours\n\n{FOUR}")
    await page(client, kb, "Forms", f"## Paper\n\n{TWO}")

    wide, tight = await query(client, kb, trial=WIDE), await query(client, kb)
    assert returned(wide) == ["Daily cap", "Daily cap", "Sending", "Recalls", "Forms"], wide["chunks"]
    assert returned(tight) == ["Daily cap", "Sending"], tight["chunks"]
    fields = ("itemId", "title", "section", "page", "location", "lanes")
    _, price, _, recalls, forms = [{k: p[k] for k in fields if k in p} for p in wide["passages"]]
    assert recalls["page"] == 1 and "page" not in price, wide["passages"]
    assert left_out(wide) == []
    assert reasons(tight) == [("Daily cap", "document_cap"), ("Recalls", "limit"), ("Forms", "below_floor")]
    capped, limited, near = left_out(tight)
    scores = [p["score"] for p in wide["passages"]]
    assert capped == {**price, "score": scores[1], "reason": "document_cap"}
    assert limited == {**recalls, "score": scores[3], "reason": "limit"}
    assert near == {**forms, "score": near["score"], "reason": "below_floor", "floor": 0.45}


@pytest.mark.parametrize(("lane", "floor_of"), [("keyword", "threshold"), ("meaning", "meaningThreshold")])
async def test_the_three_nearest_under_the_floor_of_every_lane_are_named_with_it(
    engine: AsyncEngine, tenant: str, tmp_path: Path, lane: str, floor_of: str
) -> None:
    with isolation.tenant_wide("test: whether the database has pgvector", tenant_id=tenant):
        if not await PgVectorStore(engine).ready():
            pytest.skip("This PostgreSQL has no pgvector; make db-move-image moves the local stack onto it.")
    files, embedder = KnowledgeFiles(tmp_path), ConceptEmbedder()
    async with kb_client(engine, tenant, files=files, readings=LocalReadings(files), embedder=embedder) as client:
        open_floors = {"threshold": 0.1, "meaningThreshold": 0.0}
        kb = await base(client, "Payments", {**KEYWORD, **open_floors, "searchMode": lane})
        for title, text in (("Forms", TWO), ("Sending", FOUR), ("Daily cap", SIX), ("Recalls", THREE), ("Price", FIVE)):
            await pushed(client, [kb], title, text)
        wide = await query(client, kb)
        ranked = [(c["documentTitle"], c["lanes"]) for c in wide["chunks"]]
        scores = [lanes[lane] for _, lanes in ranked]
        assert len(ranked) == 5 and scores == sorted(set(scores), reverse=True), ranked
        floor = (scores[0] + scores[1]) / 2

        embedded = embedder.texts
        strict = await query(client, kb, **{floor_of: floor})
        assert returned(strict) == [ranked[0][0]], strict["chunks"]
        assert embedder.texts - embedded <= 1, "the question is embedded once"
        both = await query(client, kb, trial={"searchMode": "hybrid"}, **{floor_of: floor})
        assert len(both["chunks"]) == 5, "the other lane's floor lets every page through"

    named = [(e["title"], e["lanes"], e["reason"], e["floor"]) for e in left_out(strict)]
    assert named == [(title, lanes, "below_floor", floor) for title, lanes in ranked[1:4]]
    assert left_out(both) == []


async def test_a_reranked_query_names_what_the_reranker_and_the_limits_left_out_and_asks_no_model_more(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    fake = FakeQuery({"daily limit": 9, "25 dollars": 9, "before five": 7, "recalled": 5, "stamped": 0.5})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        settings = {"searchMode": "keyword", "rerank": True, "threshold": 0.45, "chunksPerDocument": 1, "chunkLimit": 2}
        kb = await base(client, "Payments", settings)
        await page(client, kb, "Daily cap", f"## Rule\n\n{SIX}\n\n## Price\n\n{FIVE}")
        stamped = "A domestic wire transfer is stamped by the desk."
        for title, text in (("Sending", FOUR), ("Recalls", THREE), ("Stamps", stamped), ("Forms", TWO)):
            await page(client, kb, title, text)
        found = await query(client, kb, trial={"answer": True})
    assert returned(found) == ["Daily cap", "Sending"] and found["rerank"]["dropped"] == 1, found
    # The five chunks over the floor and the one under it are scored in one call; the answer is written from two.
    calls = [("rerank", (ASK, 6, "bank-standard")), ("answer", (ASK, 2, "bank-standard"))]
    assert fake.asked == calls, fake.asked
    assert reasons(found) == [
        ("Daily cap", "document_cap"),
        ("Recalls", "limit"),
        ("Stamps", "reranked_out"),
        ("Forms", "below_floor"),
    ]


@pytest.mark.parametrize("bases", [1, 2], ids=["in-one-base", "in-a-second-base"])
async def test_a_document_whose_text_another_one_answers_for_is_named(client: httpx.AsyncClient, bases: int) -> None:
    kbs = [await base(client, name, KEYWORD) for name in ("Payments", "Branches")[:bases]]
    for kb, source in ((kbs[0], "Head office"), (kbs[-1], "Branch desk")):
        await pushed(client, [kb], "Daily cap", SIX, name=source)
        assert returned(await query(client, kb)) == ["Daily cap"], source
    found = await query(client, kbs[0], alsoKbIds=kbs[1:])
    [answers] = found["chunks"]
    assert reasons(found) == [("Daily cap", "same_text")]
    [copy] = left_out(found)
    assert copy["itemId"] != answers["documentId"] and copy["lanes"] == answers["lanes"], (copy, answers)


async def test_at_most_ten_are_named_best_first_and_at_most_three_of_them_near_misses(
    client: httpx.AsyncClient,
) -> None:
    """Thirteen pages over the floor and four under it, asked for 1, 5 and 8 chunks."""
    kb = await base(client, "Payments", {**KEYWORD, "threshold": 0.6})
    texts = [TWO, THREE, *[FOUR] * 5, *[SIX] * 4, *[FIVE] * 4, THREE, TWO]
    for n, text in enumerate(texts):
        await page(client, kb, f"Note {n}", f"{text} Desk {n} keeps this note.")
    ranked = [c["lanes"]["keyword"] for c in (await query(client, kb, trial=WIDE))["chunks"]]
    assert len(ranked) == 17 and ranked == sorted(ranked, reverse=True) and ranked[12] > 0.6 > ranked[13], ranked
    replies = {limit: await query(client, kb, trial={"limit": limit}) for limit in (1, 5, 8)}
    assert [len(found["chunks"]) for found in replies.values()] == [1, 5, 8]
    for limit, past_it, near in ((1, 10, 0), (5, 8, 2), (8, 5, 3)):
        named = [(e["lanes"]["keyword"], e["reason"]) for e in left_out(replies[limit])]
        over = [(score, "limit") for score in ranked[limit : limit + past_it]]
        assert named == over + [(score, "below_floor") for score in ranked[13 : 13 + near]], limit


async def test_only_documents_the_askers_search_covers_are_named(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient
) -> None:
    """A viewer asks their team's base, narrowed three ways that each cover the same three documents. A document in
    another team's base, outside the base's scope, outside what was asked for, or retired is not named, whether it
    matches, nearly matches or holds the text of the one that answers."""
    scoped = {**KEYWORD, "threshold": 0.7, "chunkLimit": 1, "scopeCollections": ["Lending", "Cards"]}
    kb = await base(client, "Payments", scoped)
    everything = {**KEYWORD, "threshold": 0.1, "chunkLimit": 20}
    unscoped = await base(client, "Everything", everything)
    other_team = {"X-Team-Id": "team_fraud"}
    fraud = {"name": "Fraud", "owner": "b@x.com", "retrieval": everything}
    theirs = data(await client.post("/v1/knowledge-bases", json=fraud, headers=other_team), 201)["id"]

    async def put(
        place: str, title: str, text: str, kbs: list[str], team: dict[str, str], *, collection: str = "Lending"
    ) -> str:
        """An indexed document. Every collection but Cards holds loan documents a person has checked."""
        checked = collection != "Cards"
        product = [{"key": "product", "from": f"static:{'loans' if checked else 'cards'}"}]
        source = {"type": "push", "name": f"{place}: {title}", "kbIds": kbs, "collection": collection}
        made = data(await client.post("/v1/sources", json={**source, "metadataMapping": product}, headers=team), 201)
        item = {"name": title, "title": title, "text": text}
        sent = data(await client.post(f"/v1/sources/{made['id']}/items", json=item, headers=team))["item"]
        assert sent["status"] == "indexed", sent
        if checked:
            data(await client.post(f"/v1/items/{sent['id']}/verify", json={"verified": True}, headers=team))
        return str(sent["id"])

    async def matches(kb_id: str, team: dict[str, str]) -> list[str]:
        body = {"kbIds": [kb_id], "question": ASK}
        reply = data(await client.post("/v1/knowledge-bases/search", json=body, headers=team))
        return [p["title"] for p in reply["passages"]]

    ours = [kb, unscoped]
    covered = [
        await put("Lending", title, text, ours, {})
        for title, text in (("Daily cap", SIX), ("Price", FIVE), ("Recalls", THREE))
    ]
    retired: list[str] = []
    for place, kbs, team, collection in (
        ("Archive", ours, {}, "Archive"),
        ("Cards", ours, {}, "Cards"),
        ("Retired", ours, {}, "Lending"),
        ("Fraud", [theirs], other_team, "Lending"),
    ):
        ids = [
            await put(place, title, text, kbs, team, collection=collection)
            for title, text in ((f"{place} match", SIX), (f"{place} near", FOUR), ("Daily cap", SIX))
        ]
        retired += ids if place == "Retired" else []
        found_there = await matches(kbs[-1], team)
        assert {f"{place} match", f"{place} near"} <= set(found_there), (place, found_there)
        assert found_there.count("Daily cap") == 1, f"the copy is read as one: {found_there}"
    for item_id in retired:
        data(await client.put(f"/v1/items/{item_id}/retired"))

    loans = {"match": "all", "conditions": [{"key": "product", "op": "is", "value": "loans"}]}
    async with _signed_in(engine, tenant, "ravi@harborpine.example", DEV_TEAM, {DEV_TEAM: "viewer"}) as ravi:
        asks: tuple[dict[str, Any], ...] = ({"collection": "Lending"}, {"filters": loans}, {"verifiedOnly": True})
        replies = [await query(ravi, kb, alsoKbIds=[theirs], **narrowing) for narrowing in asks]
    assert [[c["documentId"] for c in found["chunks"]] for found in replies] == [covered[:1]] * 3, replies
    for narrowing, found in zip(asks, replies, strict=True):
        assert reasons(found) == [("Price", "limit"), ("Recalls", "below_floor")], narrowing
        assert [e["itemId"] for e in left_out(found)] == covered[1:], narrowing


async def test_a_search_and_an_answer_do_not_carry_the_list(client: httpx.AsyncClient) -> None:
    kb = await base(client, "Payments", {**KEYWORD, "chunkLimit": 1})
    await page(client, kb, "Daily cap", SIX)
    await page(client, kb, "Price", FIVE)
    asked = {"kbIds": [kb], "question": ASK}
    searched = await client.post("/v1/knowledge-bases/search", json=asked)
    answered = await client.post("/v1/knowledge-bases/answers", json=asked)
    assert [p["title"] for p in data(searched)["passages"]] == ["Daily cap"], searched.text
    assert [c["title"] for c in data(answered)["citations"]] == ["Daily cap"], answered.text
    assert "leftOut" not in searched.text and "leftOut" not in answered.text
    assert reasons(await query(client, kb)) == [("Price", "limit")], "the query names what both left out"
    assert left_out(await query(client, kb, "weather forecast tomorrow in Lisbon")) == []
