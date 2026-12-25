"""Questions over indexed knowledge, by failure mode: the answering passage not ranked first or missing
its page and section, a question nothing answers returning a weak passage that shares a few of its words, a
never-indexed knowledge base answering as if empty, a long question scoring a passage above 1 in the keyword lane,
several bases searched in one call all held to the loosest base's floor, and agents-service's search reaching another
tenant's knowledge or a knowledge base that does not exist."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S

from .conftest import kb_client
from .pdfs import HARDSHIP, RATES
from .test_bases_and_sources import data
from .test_sync import file_source, upload


def agents(tenant: str, scopes: tuple[str, ...] = ("knowledge:view",)) -> dict[str, str]:
    token = mint_service_token(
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
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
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


async def test_bases_searched_together_each_keep_their_own_floor(client: httpx.AsyncClient) -> None:
    """One call over a strict base and a loose one used the lowest floor for both, so the strict base returned a
    passage its own settings leave out."""

    async def base(name: str, floor: float, title: str, text: str) -> str:
        body = {"name": name, "owner": "maya@harborpine.example"}
        kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
        settings = {"retrieval": {"searchMode": "keyword", "rerank": False, "threshold": floor}}
        data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json=settings))
        data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json={"title": title, "text": text}), 201)
        return str(kb["id"])

    # Each page holds two or three of the question's six terms: a keyword score of 0.33 to 0.5, under 0.8, over 0.1.
    strict = await base("Compliance", 0.8, "Returns", "## Returns\n\nA refund covers the courier fee of a parcel.")
    notes = "## Depot\n\nThe warehouse keeps a damaged pallet until its invoice."
    loose = await base("Field notes", 0.1, "Depot", notes)
    search = {"kbIds": [strict, loose], "question": "refund courier parcel damaged invoice warehouse"}
    found = data(await client.post("/v1/knowledge-bases/search", json=search))
    seen = [(p["kbId"], p["lanes"]) for p in found["passages"]]
    assert loose in [kb for kb, _ in seen], f"the base with a floor of 0.1 lost its passage: {seen}"
    assert strict not in [kb for kb, _ in seen], f"the base with a floor of 0.8 returned a passage under it: {seen}"
