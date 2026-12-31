"""Rerank and query rewrite, by failure mode: a step that calls a model while off, a rerank whose scores do not decide
the order or the limit, passages the reranker scored 0 filling the list given to the answer model, a passage longer
than the reranker reads dropped for a score made on its opening alone, a passage that answers left out for sitting
under a lane's floor when the reranker was never shown it, a floor that stops counting when no rerank ran, a reranker
that fails taking the search down with it, a rewritten question that is not the one searched or not shown, the agents'
search route skipping the steps the Playground runs, an answer declined because its passage names the subject in other
words, and a rewrite mode that is not built being saved."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_contracts.knowledge_answer import BlockPassage
from ops_identity.fastapi import DEV_TEAM
from ops_kb.files import KnowledgeFiles
from ops_kb.query_steps import RERANK_CHARS, QueryStepFailed, StepSpend, names_absent
from ops_kb.service import order_by_band
from ops_kb.store.knowledge import KnowledgeStore, kb_rerank_scores
from ops_service_kit.settings import Endpoint, Settings
from ops_store import isolation

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_search_filters import pushed

PAGES = [
    ("Wire cutoff", "## Cutoff\n\nA domestic wire sent after 5 pm goes out the next business day."),
    ("Wire fees", "## Fees\n\nAn outgoing domestic wire costs 25 dollars."),
]


class Piece:
    """The two fields a tie is ordered by: the fused score and the piece id."""

    def __init__(self, chunk_id: str, score: float) -> None:
        self.chunk_id, self.score = chunk_id, score


class FakeQuery:
    """A reranker and rewriter that answer as told and record what they were asked."""

    def __init__(self, scores: dict[str, float] | None = None, rewritten: str = "", fail: bool = False) -> None:
        self.by_word, self.rewritten, self.fail = scores or {}, rewritten, fail
        self.left_out: set[str] = set()
        self.asked: list[tuple[str, Any]] = []
        self.pieces: list[str] = []

    async def rewrite(
        self,
        question: str,
        instruction: str,
        *,
        alias: str,
        tenant: str,
        deadline: float | None = None,
        spend: StepSpend | None = None,
    ) -> str:
        self.asked.append(("rewrite", (question, instruction, alias)))
        if self.fail:
            raise QueryStepFailed("model_unavailable: provider_down")
        return self.rewritten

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
        self.asked.append(("rerank", (question, len(pieces), alias)))
        self.pieces = pieces
        if self.fail:
            raise QueryStepFailed("model_unavailable: provider_down")
        return [
            None if any(w in p for w in self.left_out) else next((v for w, v in self.by_word.items() if w in p), 0.0)
            for p in pieces
        ]

    async def answer(
        self,
        question: str,
        passages: Sequence[BlockPassage],
        *,
        alias: str,
        tenant: str,
        deadline: float | None = None,
        spend: StepSpend | None = None,
    ) -> str:
        self.asked.append(("answer", (question, len(passages), alias)))
        return f"{passages[0].text} [1]"


async def base_with_pages(client: httpx.AsyncClient, retrieval: dict[str, Any] | None = None) -> str:
    kb = data(
        await client.post("/v1/knowledge-bases", json={"name": "Payments", "owner": "james@harborpine.example"}), 201
    )
    for title, text in PAGES:
        data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json={"title": title, "text": text}), 201)
    if retrieval:
        data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json={"retrieval": retrieval}))
    return str(kb["id"])


async def search(client: httpx.AsyncClient, kb_id: str, question: str) -> dict[str, Any]:
    return data(await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": question}))


async def query(client: httpx.AsyncClient, kb_id: str, question: str) -> dict[str, Any]:
    return data(await client.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question}))


def reranked(fake: FakeQuery) -> list[Any]:
    return [a[1] for a in fake.asked if a[0] == "rerank"]


async def test_a_base_that_turns_rerank_off_calls_no_model(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    fake = FakeQuery({"25 dollars": 9})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        found = await search(client, await base_with_pages(client, {"rerank": False}), "domestic wire")
    assert found["passages"] and "rerank" not in found and "rewrite" not in found, found
    assert fake.asked == []


async def test_a_new_base_reranks_its_answers_and_leaves_rewrite_off(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    fake = FakeQuery({"25 dollars": 9, "5 pm": 2})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        found = await query(client, await base_with_pages(client), "domestic wire")
    assert found["rerank"]["ran"] and [c["documentTitle"] for c in found["chunks"]] == ["Wire fees", "Wire cutoff"], (
        found
    )
    assert "rewrite" not in found and len(reranked(fake)) == 1, fake.asked


async def test_a_rerank_past_its_wait_returns_the_unreranked_list_without_an_error(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_KB_SEARCH_WAIT_S", "10")
    monkeypatch.setenv("OPS_KB_RERANK_WAIT_S", "0.3")
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=SlowQuery()) as client:
        kb_id = await base_with_pages(client)
        asked = client.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": "domestic wire"})
        found = data(await asyncio.wait_for(asked, 3))
    assert len(found["chunks"]) == 2 and found["rerank"]["skipped"] == "timeout", found


async def test_rerank_scores_decide_the_order_and_the_limit_of_an_answer(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    fake = FakeQuery({"25 dollars": 9, "5 pm": 2})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, {"rerank": True})
        both = await query(client, kb_id, "domestic wire")
        data(await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"retrieval": {"chunkLimit": 1}}))
        one = await query(client, kb_id, "domestic wire")
    assert [c["documentTitle"] for c in both["chunks"]] == ["Wire fees", "Wire cutoff"], both["chunks"]
    assert both["rerank"]["ran"] and both["rerank"]["scored"] == 2 and both["rerank"]["model"] == "bank-standard"
    assert [c["documentTitle"] for c in one["chunks"]] == ["Wire fees"], one["chunks"]
    assert reranked(fake)[0] == ("domestic wire", 2, "bank-standard"), fake.asked


async def base_of_six_wire_pages(client: httpx.AsyncClient, no_answer: str) -> str:
    """A base that reranks, writes its answers and holds six documents matching "domestic wire"."""
    kb_id = await base_with_pages(client, {"rerank": True, "chunkLimit": 4})
    answer = {"shape": "answer_with_citations", "noAnswerMessage": no_answer}
    data(await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"answer": answer}))
    for title, rule in (
        ("Wire limits", "over the daily limit is held"),
        ("Wire recalls", "is recalled through the branch"),
        ("Wire forms", "needs a signed form"),
        ("Wire hours", "is taken at the counter on weekdays"),
    ):
        page = {"title": title, "text": f"## {title}\n\nA domestic wire {rule}."}
        data(await client.post(f"/v1/knowledge-bases/{kb_id}/pages", json=page), 201)
    return kb_id


async def test_passages_the_reranker_scored_0_are_dropped_and_never_reach_the_answer_model(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """Four places and six matches: the one scored 9 and the one the reranker left out stay, in that order; the four
    scored 0 do not fill the other places."""
    fake = FakeQuery({"25 dollars": 9})
    fake.left_out = {"5 pm"}
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        found = await query(client, await base_of_six_wire_pages(client, "Ask the payments desk."), "domestic wire")
    assert reranked(fake) == [("domestic wire", 6, "bank-standard")], fake.asked
    assert [p["title"] for p in found["passages"]] == ["Wire fees", "Wire cutoff"], found["passages"]
    assert [p.get("reranked") for p in found["passages"]] == [9, None], found["passages"]
    assert found["rerank"].get("dropped") == 4, found["rerank"]
    assert [a[1] for a in fake.asked if a[0] == "answer"] == [("domestic wire", 2, "bank-standard")], fake.asked


async def test_a_passage_longer_than_the_reranker_reads_is_kept_though_scored_0(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """The reranker reads the opening of a long passage and scores it 0; the answer sits past where it stopped
    reading. The passage stays, after the one scored 9, and is not counted as dropped; a short one scored 0 goes."""
    steps = " ".join(
        f"Step {n} of a returned domestic wire is logged by the payments desk before the next one starts."
        for n in range(1, 31)
    )
    answer = "A returned domestic wire is refunded within 3 business days."
    fake = FakeQuery({"25 dollars": 9})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, {"rerank": True})
        # A source with a large chunk size keeps the page whole.
        await pushed(client, [kb_id], "Wire returns", f"{steps} {answer}", ingest={"size": 1600})
        found = await query(client, kb_id, "domestic wire")
    longest = max(fake.pieces, key=len)
    assert longest.find(answer) > RERANK_CHARS, (
        f"the long page is not one piece with its answer past the cut: {[len(p) for p in fake.pieces]}"
    )
    assert [p["title"] for p in found["passages"]] == ["Wire fees", "Wire returns"], found["passages"]
    assert found["rerank"].get("dropped") == 1, found["rerank"]


async def test_a_question_whose_every_passage_scored_0_gets_the_bases_no_answer_message_and_no_answer_call(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    fake = FakeQuery()
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        found = await query(client, await base_of_six_wire_pages(client, "Ask the payments desk."), "domestic wire")
    assert reranked(fake) == [("domestic wire", 6, "bank-standard")], fake.asked
    assert (found["answer"], found.get("noAnswer")) == ("Ask the payments desk.", True), found
    assert (found["passages"], found["citations"]) == ([], []), found
    assert [a for a in fake.asked if a[0] == "answer"] == [], fake.asked


def test_scores_8_9_and_9_1_swapped_give_the_same_order() -> None:
    """Scores within a point of the best are one fit, however the point falls across a whole number."""
    near, far = Piece("a", 0.9), Piece("b", 0.8)
    for scores in ([8.9, 9.1], [9.1, 8.9]):
        ordered = [p.chunk_id for p, _ in order_by_band(list(zip([near, far], scores, strict=True)))]
        assert ordered == ["a", "b"], (scores, ordered)
    below = [p.chunk_id for p, _ in order_by_band([(far, 9.1), (near, 7.0)])]
    assert below == ["b", "a"], below


async def test_a_cached_score_is_not_asked_again(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    """The same question over the same pieces scores the same on every ask, because the model is asked once."""
    fake = FakeQuery({"25 dollars": 9.0, "5 pm": 8.0})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, {"rerank": True})
        first = await query(client, kb_id, "domestic wire")
        fake.by_word = {"25 dollars": 8.0, "5 pm": 9.5}
        second = await query(client, kb_id, "domestic wire")
    assert len(reranked(fake)) == 1, fake.asked
    assert [c["documentTitle"] for c in second["chunks"]] == [c["documentTitle"] for c in first["chunks"]]


async def test_a_score_made_under_another_scoring_prompt_is_asked_again(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeQuery({"25 dollars": 9.0, "5 pm": 8.0})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, {"rerank": True})
        await query(client, kb_id, "domestic wire")
        monkeypatch.setattr("ops_kb.service.RERANK_SYSTEM", "Score the passages another way.")
        await query(client, kb_id, "domestic wire")
    assert len(reranked(fake)) == 2, fake.asked


async def test_a_piece_the_reranker_leaves_out_keeps_no_score_and_is_asked_again(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    fake = FakeQuery({"25 dollars": 9.0, "5 pm": 8.0})
    fake.left_out = {"5 pm"}
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, {"rerank": True})
        await query(client, kb_id, "domestic wire")
        fake.left_out = set()
        await query(client, kb_id, "domestic wire")
    assert [n for _, n, _ in reranked(fake)] == [2, 1], fake.asked


async def test_a_score_cache_that_fails_ranks_by_the_model_and_the_query_answers(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cache read and write the database refuses (here a table it does not have): the query answers, ranked by the
    model's scores."""
    fake = FakeQuery({"25 dollars": 8.0, "5 pm": 9.5})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, {"rerank": True})
        gone = sa.Table(
            "kb_rerank_scores_gone", sa.MetaData(), *(sa.Column(c.name, c.type) for c in kb_rerank_scores.c)
        )
        monkeypatch.setattr("ops_kb.store.knowledge.kb_rerank_scores", gone)
        found = await query(client, kb_id, "domestic wire")
    assert found["rerank"]["ran"] is True and len(reranked(fake)) == 1, found["rerank"]
    assert [c["documentTitle"] for c in found["chunks"]] == ["Wire cutoff", "Wire fees"], found["chunks"]


async def test_a_refused_score_cache_leaves_the_request_transaction_usable(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = sa.Table("kb_rerank_scores_gone", sa.MetaData(), *(sa.Column(c.name, c.type) for c in kb_rerank_scores.c))
    monkeypatch.setattr("ops_kb.store.knowledge.kb_rerank_scores", gone)
    store = KnowledgeStore(engine)
    with isolation.scope(tenant, DEV_TEAM):
        async with isolation.request_transaction():
            assert await store.cached_scores(tenant, "q", "m", ["d"]) == {}
            await store.save_scores(tenant, "q", "m", {"d": 1.0})
            # A statement after both, in the same transaction, which an aborted PostgreSQL transaction refuses.
            assert await store.items(tenant) == []


async def test_a_failing_reranker_leaves_the_fused_search_and_says_why(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    fake = FakeQuery(fail=True)
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        found = await query(client, await base_with_pages(client, {"rerank": True}), "domestic wire")
    assert len(found["chunks"]) == 2, found
    assert found["rerank"] == {"ran": False, "model": "bank-standard", "scored": 0,
                               "skipped": "model_unavailable: provider_down", "ms": found["rerank"]["ms"]}  # fmt: skip


@pytest.mark.parametrize(
    ("fails", "asked", "titles"),
    [(False, {}, ["Wire fees"]), (True, {}, []), (False, {"threshold": 0.6}, [])],
    ids=["reranked", "reranker-down", "the-callers-own-floor"],
)
async def test_a_passage_under_the_floor_returns_only_when_the_reranker_scores_it_well(
    engine: AsyncEngine, tenant: str, tmp_path: Path, *, fails: bool, asked: dict[str, float], titles: list[str]
) -> None:
    """Both pages hold two of the question's five words, under the base's floor of a half. The one scored 9 comes back
    and counts as an answer, the one scored 4 does not; without a rerank, or under a floor the caller set, neither."""
    fake = FakeQuery({"25 dollars": 9, "5 pm": 4}, fail=fails)
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, {"rerank": True, "searchMode": "keyword"})
        body = {"kbIds": [kb_id], "question": "domestic wire price abroad today", **asked}
        found = data(await client.post("/v1/knowledge-bases/search", json=body))
    assert [p["title"] for p in found["passages"]] == titles, found
    assert found["noAnswer"] is (not titles), found


async def test_the_rewritten_question_is_the_one_searched_and_both_are_shown(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    fake = FakeQuery(rewritten="domestic wire cutoff")
    retrieval = {
        "rerank": False,
        "rewrite": "rewrite",
        "rewriteInstructions": "Use the bank's payment terms.",
        "queryModel": "bank-fast",
    }
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb_id = await base_with_pages(client, retrieval)
        answer = data(
            await client.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": "how late can money leave"})
        )
    assert answer["rewrite"]["asked"] == "how late can money leave", answer["rewrite"]
    assert answer["rewrite"]["rewritten"] == "domestic wire cutoff", answer["rewrite"]
    assert answer["passages"] and answer["passages"][0]["title"] == "Wire cutoff", answer["passages"]
    # The base's answer is written from the question as asked, on the same alias.
    assert fake.asked == [
        ("rewrite", ("how late can money leave", "Use the bank's payment terms.", "bank-fast")),
        ("answer", ("how late can money leave", 2, "bank-fast")),
    ]


async def test_a_rewrite_mode_that_is_not_built_is_refused(client: httpx.AsyncClient) -> None:
    kb_id = await base_with_pages(client)
    refused = await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"retrieval": {"rewrite": "expand"}})
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "invalid_retrieval", refused.text


class SlowQuery(FakeQuery):
    """A model that never answers in time."""

    async def rewrite(
        self,
        question: str,
        instruction: str,
        *,
        alias: str,
        tenant: str,
        deadline: float | None = None,
        spend: StepSpend | None = None,
    ) -> str:
        await asyncio.sleep(60)
        return question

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
        await asyncio.sleep(60)
        return []


async def test_a_slow_model_is_cut_at_the_search_wait_and_the_search_still_answers(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rewrite shares `kb_search_wait_s` with the question's embedding: past it the rewrite is skipped as it is when
    the model fails, and the fused search answers before its caller stops waiting."""
    monkeypatch.setenv("OPS_KB_SEARCH_WAIT_S", "0.5")
    # The query route's own rerank wait must not extend the search route, whose callers wait 5 s.
    monkeypatch.setenv("OPS_KB_RERANK_WAIT_S", "10")
    retrieval = {"rerank": True, "rewrite": "rewrite"}
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=SlowQuery()) as client:
        kb_id = await base_with_pages(client, retrieval)
        found = await asyncio.wait_for(search(client, kb_id, "domestic wire"), 3)
    assert (found["rewrite"]["rewritten"], found["rewrite"]["skipped"]) == (None, "timeout"), found["rewrite"]
    assert len(found["passages"]) == 2, found


def test_the_search_wait_ends_before_any_caller_of_the_search_stops_waiting() -> None:
    # tools-service waits 5 s for kb-service (services/tools-service/src/ops_tools/__main__.py, `client`), and
    # agents-service an endpoint's default timeout.
    tools_wait_s = 5.0
    default = Settings.model_fields["kb_search_wait_s"].default
    assert default < min(tools_wait_s, Endpoint.model_fields["timeout_s"].default), default


async def test_the_reranker_reads_each_piece_under_its_document_and_heading(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """A piece such as "Led by Dana" says nothing about what it belongs to; its document title and heading do."""
    fake = FakeQuery({"25 dollars": 9})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        await query(client, await base_with_pages(client, {"rerank": True}), "domestic wire")
    fees = next(p for p in fake.pieces if "25 dollars" in p)
    assert fees.startswith("Wire fees") and "Fees" in fees.split("25 dollars")[0], fees


def test_a_subject_no_cited_passage_mentions_is_named_so_the_answer_is_declined() -> None:
    claims = "Claims intake service levels Measure Target photo upload success rate 98 percent"
    question = "What is the photo upload success rate for the clinic scheduling service?"
    assert names_absent(question, [claims]) == ["clinic scheduling"]
    assert names_absent("What is the photo upload success rate target for the claims intake redesign?", [claims]) == []
    owner = "Who owns the reads target of the meter data platform?"
    assert names_absent(owner, ["Reads target | 98 percent"], ["meter-data-service-levels"]) == []


def test_a_subject_is_still_absent_when_its_initials_are_only_ordinary_words_of_the_passage() -> None:
    wires = "Wire cutoff A wire sent after 5 pm goes out the next day. It is for the bank and to the account."
    for q in (
        "What is the ticket handling service?",
        "Who staffs the fraud operations team?",
        "Who runs the information technology team?",
        "Who owns the agent network platform?",
    ):
        assert names_absent(q, [wires]) != [], q
    # A capitalised word that only starts with the initials is not their acronym.
    shouty = "FOR INTERNAL USE. ATTENTION: the CSV export lists each PRODUCT."
    for q in ("Who runs the finance operations team?", "Who owns the customer support platform?"):
        assert names_absent(q, [shouty]) != [], q


def test_a_subject_named_in_other_words_than_its_passage_is_not_absent() -> None:
    cases = [
        ("Who approves refunds on the new billing portal?", "Billing portal Credit notes are approved by Marta"),
        ("Who leads the customer support team?", "Support team The Support team is led by Priya"),
        ("Who runs the Zürich office team?", "Zurich office The Zurich office is run by Renee"),
        ("Who runs the Paris office team?", "Bureau de Paris Les équipes de Paris sont dirigées par Léa"),
        ("How does the e-commerce checkout portal load?", "Ecommerce checkout The Ecommerce checkout page loads fast"),
        ("Who leads the human resources team?", "Escalations HR leads the escalation process"),
        ("Who owns the customer relationship management platform?", "Tools The CRM is owned by sales operations"),
        ("What is the fleet service\u2019s van rule?", "Fleet service The fleet services vans are inspected"),
    ]
    assert [(q, names_absent(q, [passage])) for q, passage in cases] == [(q, []) for q, _ in cases]


def test_a_hyphenated_word_names_a_subject_part_by_part_only_in_a_title() -> None:
    """A title is often a file name, its words between hyphens; "real-time" in a passage is no mention of time."""
    asked = "Who owns the time to recover the Credit decision engine target for the small business lending portal?"
    row = "Service levels Measure | Target | Owner Time to recover the Credit decision engine | fifteen minutes"
    assert names_absent(asked, [row], ["sb-lending-service-levels.xlsx"]) == []
    alerts = "The desk sends real-time alerts on card payments."
    assert names_absent("Who owns the time tracking system?", [alerts], ["card-alerts.pdf"]) == ["time tracking"]


def test_a_tie_band_of_zero_orders_by_the_rerank_score_alone() -> None:
    """The band is a setting: at zero, a piece a tenth of a point below the best is not tied with it."""
    near, far = Piece("a", 0.9), Piece("b", 0.8)
    ordered = [p.chunk_id for p, _ in order_by_band([(near, 8.9), (far, 9.0)], tie=0.0)]
    assert ordered == ["b", "a"], ordered
