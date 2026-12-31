"""Questions over indexed knowledge, by failure mode: the answering passage not ranked first or missing
its page and section, a question nothing answers returning a weak passage that shares a few of its words, a
never-indexed knowledge base answering as if empty, a long question scoring a passage above 1 in the keyword lane,
agents-service's search reaching another tenant's knowledge or a knowledge base that does not exist, a base of
long documents held to a fixed number of passages of each whatever it needs, a search that returns weak passages
on another subject without saying that none of them answers, and a page missed by a question with a word it says."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import dev_service_signer
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_kb.files import KnowledgeFiles
from ops_kb.query_steps import RERANK_CHARS, StepSpend
from ops_kb.store.vectors import PgVectorStore
from ops_store import isolation

from .conftest import kb_client, sync_run
from .pdfs import HARDSHIP, RATES
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_rerank_and_rewrite import FakeQuery
from .test_search_filters import base, pushed
from .test_sync import file_source, upload
from .vectors_fake import ConceptEmbedder

pytestmark = pytest.mark.usefixtures("sections_apart")


class ByQuestion(FakeQuery):
    """A reranker that reads the question alone: every passage answers a question about a cost, none any other."""

    async def scores(
        self,
        question: str,
        pieces: list[str],
        *,
        alias: str,
        tenant: str,
        deadline: float | None = None,
        spend: StepSpend | None = None,
    ) -> Sequence[float | None]:
        return [9.0 if "cost" in question else 0.0 for _ in pieces]


def agents(tenant: str, scopes: tuple[str, ...] = ("knowledge:view",)) -> dict[str, str]:
    token = service_token(
        dev_service_signer(),
        service="agents",
        audience="kb",
        tenant_id=tenant,
        ttl_s=TEST_TOKEN_TTL_S,
        scopes=list(scopes),
    )
    return {"Authorization": f"Bearer {token}"}


async def indexed_kb(client: httpx.AsyncClient) -> dict[str, Any]:
    src = await file_source(client)
    body = {"name": "Lending", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    await upload(client, src["id"], "hardship.pdf", HARDSHIP)
    await upload(client, src["id"], "rates.pdf", RATES)
    await sync_run(client, src["id"])
    return kb


async def ask(client: httpx.AsyncClient, kb_id: str, question: str) -> dict[str, Any]:
    return data(await client.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question}))


async def test_the_answering_passage_comes_first_with_page_and_section(client: httpx.AsyncClient) -> None:
    kb = await indexed_kb(client)
    answer = await ask(client, kb["id"], "How many mortgage payments can a borrower who lost their job defer?")
    top = answer["citations"][0]
    assert (top["title"], top["page"], top["version"]) == ("Mortgage Hardship Policy", 1, "v1"), answer["citations"]
    assert "Eligibility" in top["section"] and "three mortgage payments" in top["snippet"]
    scores = [c["score"] for c in answer["chunks"]]
    assert scores == sorted(scores, reverse=True) and not answer.get("noAnswer")


async def test_a_question_nothing_answers_returns_no_passage(client: httpx.AsyncClient) -> None:
    kb = await indexed_kb(client)
    answer = await ask(client, kb["id"], "What will the weather be in Lisbon tomorrow?")
    assert (answer["citations"], answer["noAnswer"]) == ([], True), answer
    weak = await ask(client, kb["id"], "Which mortgage brokers sell travel insurance?")
    assert weak["citations"] == [], "two of five terms shared with the rate sheet is not an answer"
    one = await ask(client, kb["id"], "mortgage")
    assert one["citations"] != [], "a one-word question is answered by a passage with that word"
    long = (
        "Check this customer notice and the hold worked out for it against the policy handbook: "
        "is the notice complete, and how many mortgage payments can a borrower who lost their job defer? "
        "Cite the handbook for each point."
    )
    padded = await ask(client, kb["id"], long)
    assert padded["citations"] and "three mortgage payments" in padded["citations"][0]["snippet"], padded


async def test_a_knowledge_base_that_never_indexed_says_so(client: httpx.AsyncClient) -> None:
    kb = data(await client.post("/v1/knowledge-bases", json={"name": "Empty", "owner": "maya@x.com"}), 201)
    r = await client.post(f"/v1/knowledge-bases/{kb['id']}/query", json={"question": "fixed rate"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_indexed", r.text


async def test_a_long_question_scores_a_passage_holding_all_its_words_at_most_1(client: httpx.AsyncClient) -> None:
    """The keyword score is a share of the question's terms: nine terms, all held by one passage, are not 1.5."""
    body = {"name": "Deliveries", "owner": "maya@harborpine.example"}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    settings = {"retrieval": {"searchMode": "keyword", "rerank": False}}
    data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json=settings))
    window = "The driver brings each vaccine pallet in a chilled crate to the depot dock gate before Tuesday dawn."
    page = {"title": "Cold-chain delivery windows", "text": f"## Windows\n\n{window}"}
    data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=page), 201)
    question = "driver vaccine pallet chilled crate depot dock gate dawn"
    answer = await ask(client, kb["id"], question)
    scores = [float(p["lanes"]["keyword"]) for p in [*answer["chunks"], *answer["passages"]]]
    assert len(scores) == 2 and min(scores) > 0, answer
    assert max(scores) <= 1, f"keyword scores {scores}"


async def keyword_hits(client: httpx.AsyncClient, kb: str, question: str) -> list[tuple[str, float]]:
    body = {"kbIds": [kb], "question": question}
    passages = data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]
    return [(p["title"], p["lanes"]["keyword"]) for p in passages]


async def test_a_page_is_found_by_the_everyday_words_it_says(client: httpx.AsyncClient) -> None:
    """The stem of each of these words stems again to another one, so a stem read as a word matches no page."""
    kb = await base(client, "Staff handbook", {"searchMode": "keyword", "rerank": False})
    await pushed(client, [kb], "Travel claims", "Send your expenses early in the month.")
    await pushed(client, [kb], "Parking", "The garage gate opens at seven.")
    others = ["purchases", "increases", "released", "leased", "university"]
    for n, word in enumerate(others):
        await pushed(client, [kb], f"Note {n}", f"The desk keeps a list about {word}.")
    found = {question: await keyword_hits(client, kb, question) for question in ["early expenses", *others]}
    said = {"early expenses": "Travel claims"} | {word: f"Note {n}" for n, word in enumerate(others)}
    assert found == {question: [(title, 1.0)] for question, title in said.items()}, found


async def test_a_page_is_found_by_the_hyphenated_word_it_says(client: httpx.AsyncClient) -> None:
    """A hyphenated word is kept whole and in parts; read as a word again, it asks for a part no page keeps."""
    kb = await base(client, "Service desk", {"searchMode": "keyword", "rerank": False})
    words = ["add-on", "follow-up", "access-rules"]
    for n, word in enumerate(words):
        await pushed(client, [kb], f"Note {n}", f"The desk keeps a list about each {word}.")
    found = {word: await keyword_hits(client, kb, word) for word in words}
    assert found == {word: [(f"Note {n}", 1.0)] for n, word in enumerate(words)}, found


async def test_a_base_given_an_indexed_source_is_indexed_and_answers_at_once(client: httpx.AsyncClient) -> None:
    first = await indexed_kb(client)
    src = data(await client.get(f"/v1/knowledge-bases/{first['id']}"))["attached"][0]["sourceId"]
    body = {"name": "Rates desk", "owner": "maya@harborpine.example"}
    desk = data(await client.post("/v1/knowledge-bases", json=body), 201)
    data(await client.post(f"/v1/knowledge-bases/{desk['id']}/sources", json={"sourceIds": [src]}))
    question = "five-year fixed mortgage rate for insured borrowers"
    search = {"kbIds": [desk["id"]], "question": question}
    found = data(await client.post("/v1/knowledge-bases/search", json=search))["passages"]
    asked = await client.post(f"/v1/knowledge-bases/{desk['id']}/query", json={"question": question})
    detail = data(await client.get(f"/v1/knowledge-bases/{desk['id']}"))
    row = next(r for r in data(await client.get("/v1/knowledge-bases"))["data"] if r["id"] == desk["id"])
    seen = ([p["title"] for p in found][:1], asked.status_code, detail["health"], row["health"])
    assert seen == (["Rate Sheet"], 200, "healthy", "healthy"), (seen, asked.text)


async def test_agents_search_stays_in_the_tokens_tenant(client: httpx.AsyncClient, tenant: str) -> None:
    kb = await indexed_kb(client)
    question = {"kbIds": [kb["id"]], "question": "five-year fixed mortgage rate for insured borrowers"}
    found = data(await client.post("/v1/knowledge-bases/search", json=question, headers=agents(tenant)))
    top = found["passages"][0]
    assert (top["kbId"], top["title"], top["page"]) == (kb["id"], "Rate Sheet", 1), top
    other = await client.post("/v1/knowledge-bases/search", json=question, headers=agents("t_other"))
    assert other.status_code == 404, other.text
    unscoped = await client.post("/v1/knowledge-bases/search", json=question, headers=agents(tenant, ()))
    assert unscoped.status_code == 403 and unscoped.json()["error"]["code"] == "scope_required", unscoped.text


async def test_a_search_passage_names_its_page_and_where_it_sits_in_the_document(
    client: httpx.AsyncClient, tenant: str
) -> None:
    """An agent cites the page and the paragraph a passage came from, as the document's pieces tab shows them."""
    kb = await indexed_kb(client)
    question = {"kbIds": [kb["id"]], "question": "How many mortgage payments can a borrower who lost their job defer?"}
    top = data(await client.post("/v1/knowledge-bases/search", json=question, headers=agents(tenant)))["passages"][0]
    pieces = data(await client.get(f"/v1/items/{top['itemId']}/chunks", params={"pageSize": 50}))["data"]
    piece = next(p for p in pieces if p["text"] == top["text"])
    assert (top["page"], top["location"], top["chunkIndex"]) == (piece["page"], piece["location"], piece["index"]), top
    assert top["location"].startswith("p. 1, ") and "Eligibility" in top["location"], top
    # The number a citation names is the one the pieces tab shows, counted from 1.
    assert top["pieceNumber"] == piece["pieceNumber"] == piece["index"] + 1, (top, piece)


async def test_agents_list_the_tokens_tenants_knowledge_bases(client: httpx.AsyncClient, tenant: str) -> None:
    kb = data(await client.post("/v1/knowledge-bases", json={"name": "Cards", "owner": "maya@x.com"}), 201)
    refs = data(await client.get("/v1/knowledge-bases/refs", headers=agents(tenant)))
    assert refs == [{"id": kb["id"], "name": "Cards"}]
    assert data(await client.get("/v1/knowledge-bases/refs", headers=agents("t_other"))) == []


async def test_a_person_lists_and_searches_only_their_teams_bases_and_those_no_team_owns(
    client: httpx.AsyncClient,
) -> None:
    """Refs and search were for services only: a person may call them with knowledge.view, and reads their
    team's bases and the unowned ones, never another team's, which search refuses as unknown."""
    ops, fraud = {"X-Team-Id": "team_ops"}, {"X-Team-Id": "team_fraud"}
    mine = data(await client.post("/v1/knowledge-bases", json={"name": "Ops", "owner": "a@x.com"}, headers=ops), 201)
    theirs = data(
        await client.post("/v1/knowledge-bases", json={"name": "Fraud", "owner": "b@x.com"}, headers=fraud), 201
    )
    refs = data(await client.get("/v1/knowledge-bases/refs", headers=ops))
    assert mine["id"] in [r["id"] for r in refs] and theirs["id"] not in [r["id"] for r in refs], refs
    ask_mine = {"kbIds": [mine["id"]], "question": "fixed rate"}
    ask_theirs = {"kbIds": [theirs["id"]], "question": "fixed rate"}
    assert (await client.post("/v1/knowledge-bases/search", json=ask_mine, headers=ops)).status_code == 200
    refused = await client.post("/v1/knowledge-bases/search", json=ask_theirs, headers=ops)
    assert refused.status_code == 404, refused.text


async def test_an_agent_citing_a_retired_base_still_answers_from_its_others(
    engine: AsyncEngine, client: httpx.AsyncClient, tenant: str
) -> None:
    """A deleted base was an unknown id, so every search naming it was refused and the agent lost all its
    knowledge. A retired base is skipped; an id kb-service never had is still refused, as is another tenant's."""
    gone = await indexed_kb(client)
    shared = [x["sourceId"] for x in data(await client.get(f"/v1/knowledge-bases/{gone['id']}"))["sources"]]
    body = {"name": "Rates desk", "owner": "maya@harborpine.example", "sourceIds": shared}
    kept = data(await client.post("/v1/knowledge-bases", json=body), 201)
    async with kb_client(engine, tenant, email="maya@harborpine.example") as maya:
        assert (await maya.delete(f"/v1/knowledge-bases/{gone['id']}")).status_code == 204
    assert (await client.get(f"/v1/knowledge-bases/{gone['id']}")).status_code == 404
    question = {"kbIds": [gone["id"], kept["id"]], "question": "five-year fixed mortgage rate for insured borrowers"}
    found = data(await client.post("/v1/knowledge-bases/search", json=question, headers=agents(tenant)))
    assert found["passages"] and {p["kbId"] for p in found["passages"]} == {kept["id"]}, found
    only_gone = {**question, "kbIds": [gone["id"]]}
    assert (
        data(await client.post("/v1/knowledge-bases/search", json=only_gone, headers=agents(tenant)))["passages"] == []
    )
    never = {**question, "kbIds": ["kb_never_made", kept["id"]]}
    assert (await client.post("/v1/knowledge-bases/search", json=never, headers=agents(tenant))).status_code == 404
    other = await client.post("/v1/knowledge-bases/search", json=only_gone, headers=agents("t_other"))
    assert other.status_code == 404, other.text


@pytest.mark.parametrize("rerank", [False, True], ids=["fused", "reranked"])
async def test_a_base_saved_with_five_passages_per_document_returns_five_of_one(
    engine: AsyncEngine, tenant: str, tmp_path: Path, rerank: bool
) -> None:
    """Six sections of one document match. `chunksPerDocument` cuts the fused list when rerank is off and the reranked
    one when it is on: 3 on a new base, 5 once saved, and 2 for the one test query that tries 2 and saves nothing."""
    question = "repayment charge on a loan"
    cases = ("one", "two", "three", "four", "five", "six")
    text = "\n\n".join(f"## Case {n}\n\nAn early repayment charge applies to this loan in case {n}." for n in cases)
    fake = FakeQuery({"repayment": 9})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as http:
        settings = {"searchMode": "keyword", "rerank": rerank}
        body = {"name": "Loans", "owner": "james@harborpine.example", "retrieval": settings}
        kb = data(await http.post("/v1/knowledge-bases", json=body), 201)
        url = f"/v1/knowledge-bases/{kb['id']}"
        data(await http.post(f"{url}/pages", json={"title": "Loan cases", "text": text}), 201)

        async def sections() -> list[str]:
            search = {"kbIds": [kb["id"]], "question": question}
            reply = data(await http.post("/v1/knowledge-bases/search", json=search))
            assert ("rerank" in reply and reply["rerank"]["ran"]) is rerank, reply
            assert len({p["itemId"] for p in reply["passages"]}) == 1, reply["passages"]
            return [p["section"] for p in reply["passages"]]

        new = await sections()
        assert len(new) == 3, f"a new base returns three passages of one document: {new}"
        assert kb["retrieval"].get("chunksPerDocument") == 3, f"a new base's retrieval settings: {kb['retrieval']}"
        saved = data(await http.patch(url, json={"retrieval": {"chunksPerDocument": 5}}))
        assert saved["retrieval"]["chunksPerDocument"] == 5, saved["retrieval"]
        five = await sections()
        assert len(five) == len(set(five)) == 5, five
        trial = {"question": question, "trial": {"chunksPerDocument": 2}}
        tried = data(await http.post(f"{url}/query", json=trial))
        assert len(tried["chunks"]) == 2, [c["location"] for c in tried["chunks"]]
        assert data(await http.get(url))["retrieval"]["chunksPerDocument"] == 5, "a trial saves nothing"


async def test_a_search_nothing_answers_says_so_and_still_returns_what_it_found(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """The base admits every passage, so a question on another subject still returns some. `noAnswer` is asked of one
    base with both outcomes, in each lane, with the base's two answer thresholds moved, and after a rerank. The rerank
    score decides in place of the lanes for a passage the reranker read whole; for one longer than it is shown, whose
    start it scored 0, the lane scores decide."""
    with isolation.tenant_wide("test: whether the database has pgvector", tenant_id=tenant):
        has_vectors = await PgVectorStore(engine).ready()
    if not has_vectors:
        pytest.skip("This PostgreSQL has no pgvector; make db-move-image moves the local stack onto it.")
    files = KnowledgeFiles(tmp_path)
    async with kb_client(
        engine, tenant, files=files, readings=LocalReadings(files), embedder=ConceptEmbedder(), query_model=ByQuestion()
    ) as http:
        admits_all = {"searchMode": "hybrid", "rerank": False, "threshold": 0.1, "meaningThreshold": 0.0}
        kb = await base(http, "Payments", admits_all)
        await pushed(
            http, [kb], "Wire fees", "A domestic wire costs 25 dollars. An international wire costs 45 dollars."
        )
        await pushed(http, [kb], "Wire limits", "A person may send at most 10,000 dollars a day without an approval.")

        async def search(question: str) -> dict[str, Any]:
            return data(await http.post("/v1/knowledge-bases/search", json={"kbIds": [kb], "question": question}))

        async def save(**retrieval: Any) -> None:
            data(await http.patch(f"/v1/knowledge-bases/{kb}", json={"retrieval": retrieval}))

        asked, other_subject = "what does a wire cost", "weather forecast tomorrow in Lisbon"
        answered, other = await search(asked), await search(other_subject)
        assert answered["passages"][0]["title"] == "Wire fees", answered["passages"]
        assert other["passages"] and other["lanes"]["ran"] == ["keyword", "meaning"], other
        assert other.get("noAnswer") is True, f"no passage comes near the question, and the reply holds {[*other]}"
        assert answered.get("noAnswer") is False, answered
        new = data(await http.get(f"/v1/knowledge-bases/{kb}"))["retrieval"]
        assert (new["answerThreshold"], new["answerMeaningThreshold"]) == (0.65, 0.45), new
        await save(answerMeaningThreshold=0.0)
        assert (await search(other_subject))["noAnswer"] is False, "the base takes any meaning score as an answer"

        # The keyword lane alone: two of the question's four words are half its score.
        await save(searchMode="keyword")
        half = await search("domestic wire forecast Lisbon")
        assert [p["lanes"] for p in half["passages"]] == [{"keyword": 0.5}], half["passages"]
        assert half["noAnswer"] is True, half
        await save(answerThreshold=0.5)
        assert (await search("domestic wire forecast Lisbon"))["noAnswer"] is False, "a score at the threshold answers"
        nothing = await search("Lisbon")
        assert (nothing["passages"], nothing["noAnswer"]) == ([], True), nothing

        steps = " ".join(f"Step {n} of a returned payment is logged by the desk before the next." for n in range(1, 45))
        await pushed(http, [kb], "Returned payments", steps, ingest={"size": 1600})
        await save(rerank=True, answerThreshold=0.65)
        answered = await search(asked)
        assert answered["rerank"]["ran"] and answered["passages"] and answered["noAnswer"] is False, answered
        for question, lane_score, no_answer in (
            ("returned payment", 1.0, False),
            ("returned payment forecast Lisbon", 0.5, True),
        ):
            cut = await search(question)
            assert [(p["title"], p["reranked"]) for p in cut["passages"]] == [("Returned payments", 0)], cut
            assert len(cut["passages"][0]["text"]) > RERANK_CHARS, "the reranker is shown only the start of the passage"
            assert cut["passages"][0]["lanes"] == {"keyword": lane_score}, cut
            assert cut["noAnswer"] is no_answer, f"keyword {lane_score} on a passage cut for the reranker: {cut}"
