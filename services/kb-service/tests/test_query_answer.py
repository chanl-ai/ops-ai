"""The query route's written answer, by failure mode: a base whose shape is answer_with_citations gets the first
passage's 280-character snippet instead of an answer, so a fact further into the passage is never said; an answer that
cites no passage is shown though the base withholds one; a model that cannot answer fails the query instead of giving
the passages back with the reason; the reply does not say which of the passages it lists the answer came from, or
marks one when no answer was written."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles
from ops_kb.query_steps import RERANK_SYSTEM, REWRITE_SYSTEM, ModelsQuery, StepSpend
from ops_kb.store.knowledge import kb_bases
from ops_service_kit.model_calls import ModelCalls

from .conftest import kb_client
from .test_bases_and_sources import data

# The fee sits well past the first 280 characters of its passage, where a snippet cuts it off.
LEAD = "Outgoing wires are sent through the bank's correspondent network and settle the same business day. " * 4
FACT = "An outgoing international wire costs 45 dollars."
NO_ANSWER = "I could not find that in the payments handbook."


class ScriptedChat:
    """models-service's chat route as kb-service's query model calls it: answers from the passages it was sent, citing
    passage 1 unless told not to, or refuses as a down provider does."""

    def __init__(
        self,
        *,
        cite: bool = True,
        down: bool = False,
        delay_s: float = 0.0,
        names_passages: bool = False,
        found: bool = True,
        says: str | None = None,
        no_temperature: bool = False,
        silent: str | None = None,
        late: str | None = None,
        other: str | None = None,
        facts: Sequence[str] | None = None,
    ) -> None:
        # names_passages: the model lists the passage numbers it used and leaves [n] out of its sentence, as
        # gpt-4.1-mini does when a tool call forces the shape of its answer.
        self.cite, self.down, self.delay_s, self.names_passages = cite, down, delay_s, names_passages
        # found: whether the model says the passages state the answer for the very subject the question names.
        self.found = found
        self.says = says
        # other: what the model says a second passage states instead, when it finds that two passages differ.
        self.other = other
        # facts: what the model copies from the passages; it then names no passage in its answer nor in `cited`.
        self.facts = facts
        self.no_temperature = no_temperature
        # The step (rewrite, rerank or answer) whose reply comes without a token count, or after its caller's wait.
        self.silent, self.late = silent, late
        self.asked: list[dict[str, Any]] = []

    async def answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.asked.append(body)
        await asyncio.sleep(self.delay_s)
        if self.no_temperature and "temperature" in body:
            return httpx.Response(
                400, json={"error": {"code": "bad_request", "message": "temperature is not supported"}}
            )
        if self.down:
            return httpx.Response(503, json={"error": {"code": "provider_unreachable", "message": "down"}})
        sent = body["messages"][-1]["content"]
        said = self.says or (FACT if FACT in sent else "I do not know.")
        if self.names_passages:
            args = json.dumps({"answer": said, "cited": [1], "facts": None, "differ": None})
        else:
            args = json.dumps({"answer": f"{said} [1]" if self.cite else said, "found": self.found})
        if self.facts is not None:
            args = json.dumps({"answer": said, "found": True, "facts": self.facts})
        if self.other is not None:
            args = json.dumps({**json.loads(args), "differ": True, "other": self.other})
        step = {REWRITE_SYSTEM: "rewrite", RERANK_SYSTEM: "rerank"}.get(body["messages"][0]["content"], "answer")
        if step == self.late:
            await asyncio.sleep(5)
        if step == "rewrite":
            args = json.dumps({"question": "international wire fee"})
        elif step == "rerank":
            args = json.dumps({"scores": [{"n": 1, "score": 9}]})
        call = {"id": "c1", "type": "function", "function": {"name": "final_result", "arguments": args}}
        reply = {"choices": [{"message": {"role": "assistant", "tool_calls": [call]}, "finish_reason": "tool_calls"}]}
        usage = {} if step == self.silent else {"usage": {"prompt_tokens": 40, "completion_tokens": 9}}
        return httpx.Response(200, json={**reply, **usage})


async def ask(
    engine: AsyncEngine,
    tenant: str,
    tmp_path: Path,
    chat: ScriptedChat,
    *,
    question: str = "international wire fee",
    answer: dict[str, Any] | None = None,
    pages: Sequence[tuple[str, str]] = (("Wire fees", f"{LEAD}{FACT}"),),
    retrieval: dict[str, Any] | None = None,
) -> dict[str, Any]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(chat.answer), base_url="http://models")
    query = ModelsQuery(ModelCalls(http, "kb-key"))
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=query) as client:
        kb = data(
            await client.post("/v1/knowledge-bases", json={"name": "Payments", "owner": "james@harborpine.example"}),
            201,
        )
        # Rerank is on by default and asks the same scripted chat; these tests count only the written answer's call.
        patch = {"answer": {"noAnswerMessage": NO_ANSWER, **(answer or {})},
                 "retrieval": {"rerank": False, **(retrieval or {})}}  # fmt: skip
        data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json=patch))
        for title, text in pages:
            page = {"title": title, "text": f"## International wires\n\n{text}"}
            data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=page), 201)
        return data(await client.post(f"/v1/knowledge-bases/{kb['id']}/query", json={"question": question}))


async def test_an_answer_base_says_a_fact_from_past_the_snippet_with_its_citation(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    chat = ScriptedChat()
    got = await ask(engine, tenant, tmp_path, chat)
    assert FACT in got["answer"] and "[1]" in got["answer"], got["answer"]
    assert got["shape"] == "answer_with_citations" and got["citations"] and len(chat.asked) == 1, got


@pytest.mark.parametrize(
    ("message", "said"),
    [
        (NO_ANSWER, NO_ANSWER),
        (
            "I could not find that in the knowledge base.",
            "The answer written could not be tied to a page, so it is not shown.",
        ),
    ],
)
async def test_an_uncited_answer_is_withheld_and_says_why(
    engine: AsyncEngine, tenant: str, tmp_path: Path, message: str, said: str
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(cite=False), answer={"noAnswerMessage": message})
    assert got["answer"] == said and got["shape"] == "answer_with_citations", got
    assert got["noAnswer"] is True and got["answerSkipped"] == "not_cited" and FACT not in got["answer"], got


async def test_a_cited_passage_about_another_subject_is_declined_with_no_citations(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    question = "What is the international wire fee on the clinic scheduling service?"
    got = await ask(engine, tenant, tmp_path, ScriptedChat(), question=question)
    assert got["answer"] == NO_ANSWER and got["citations"] == [] and got["noAnswer"], got


async def test_a_base_that_lets_uncited_answers_through_still_declines_a_subject_no_passage_mentions(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    open_rule = {"withholdUncited": False}
    question = "What is the international wire fee on the clinic scheduling service?"
    got = await ask(engine, tenant, tmp_path, ScriptedChat(), question=question, answer=open_rule)
    assert got["noAnswer"] and got["citations"] == [] and FACT not in got["answer"], got


async def test_a_base_with_the_subject_check_off_answers_a_question_naming_a_subject_its_passages_do_not(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """The subject check reads English nouns; a base in another language, or whose passages name subjects another
    way, turns it off and keeps the withhold rule alone."""
    question = "What is the international wire fee on the clinic scheduling service?"
    got = await ask(engine, tenant, tmp_path, ScriptedChat(), question=question, answer={"declineOtherSubjects": False})
    assert not got.get("noAnswer") and FACT in got["answer"] and got["citations"], got


async def test_each_passage_keeps_its_own_score_when_scoring_takes_several_calls() -> None:
    """Each call numbers its passages from 1, so the replies are put back in the order the passages were given."""

    async def reply(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)["messages"][-1]["content"]
        rows = [{"n": int(n), "score": int(fee) / 4} for n, fee in re.findall(r"\[(\d+)\] Fee (\d+)", sent)]
        call = {
            "id": "c1",
            "type": "function",
            "function": {"name": "final_result", "arguments": json.dumps({"scores": rows})},
        }
        said = {"message": {"role": "assistant", "tool_calls": [call]}, "finish_reason": "tool_calls"}
        return httpx.Response(200, json={"choices": [said], "usage": {"prompt_tokens": 40, "completion_tokens": 9}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(reply), base_url="http://models")
    spend = StepSpend()
    scores = await ModelsQuery(ModelCalls(http, "kb-key")).scores(
        "fee", [f"Fee {n}" for n in range(24)], alias="bank-standard", tenant="t", spend=spend
    )
    assert scores == [n / 4 for n in range(24)], scores
    assert (spend.calls, spend.input_tokens) == (3, 120), spend


async def test_a_model_that_cannot_answer_gives_the_passages_back_and_says_why(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(down=True))
    assert got["shape"] == "chunks" and got["chunks"] and got["synthesisMs"] == 0, got
    assert got["answerSkipped"] == "model_unavailable: provider_unreachable", got


async def test_a_model_slower_than_the_search_wait_still_writes_the_answer(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The search wait keeps retrieval fast for its callers; the written answer has its own, longer wait."""
    monkeypatch.setenv("OPS_KB_SEARCH_WAIT_S", "0.1")
    got = await ask(engine, tenant, tmp_path, ScriptedChat(delay_s=0.4))
    assert got["shape"] == "answer_with_citations" and FACT in got["answer"], got
    assert "answerSkipped" not in got, got


async def test_an_answer_past_its_wait_says_it_is_slow_and_does_not_pass_a_passage_off_as_the_answer(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPS_KB_ANSWER_WAIT_S", "0.1")
    got = await ask(engine, tenant, tmp_path, ScriptedChat(delay_s=0.6))
    assert got["answerSkipped"] == "timeout" and got["shape"] == "chunks" and got["chunks"], got
    assert "taking longer" in got["answer"] and LEAD[:40] not in got["answer"], got["answer"]


async def test_a_not_found_verdict_with_no_sentence_is_a_decline_not_a_failed_answer(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(found=False, cite=False, says=" "))
    assert got["noAnswer"] is True and got["answer"] == NO_ANSWER and "answerSkipped" not in got, got


async def test_the_answer_is_asked_at_temperature_zero_and_again_without_it_for_a_model_that_takes_none(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    chat = ScriptedChat(no_temperature=True)
    got = await ask(engine, tenant, tmp_path, chat)
    assert FACT in got["answer"] and "answerSkipped" not in got, got
    assert chat.asked[0]["temperature"] == 0 and "temperature" not in chat.asked[-1], chat.asked


async def test_a_declined_answer_is_marked_and_cites_no_passage(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(cite=False))
    assert got["answer"] == NO_ANSWER and got["noAnswer"] is True and got["citations"] == [], got


async def test_an_answer_that_names_its_passages_apart_from_its_sentence_is_cited_not_withheld(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(names_passages=True))
    assert FACT in got["answer"] and "[1]" in got["answer"] and got["answer"] != NO_ANSWER, got
    assert got["citations"] and "noAnswer" not in got, got


@pytest.mark.parametrize(("other", "shown"), [("The guide states 40 dollars [2].", True), ("It is 40 [7].", False)])
async def test_an_answer_says_what_a_source_that_disagrees_states_and_cites_both(
    engine: AsyncEngine, tenant: str, tmp_path: Path, other: str, shown: bool
) -> None:
    pages = (("Wire fees", FACT), ("Branch guide", "An outgoing international wire costs 40 dollars."))
    got = await ask(engine, tenant, tmp_path, ScriptedChat(says=FACT, other=other), pages=pages)
    assert got["answer"] == (f"{FACT} [1] {other}" if shown else f"{FACT} [1]"), got["answer"]
    assert [c["cited"] for c in got["chunks"]] == [True, shown], got["chunks"]


OTHER_FEE = "An outgoing international wire costs 40 dollars."


@pytest.mark.parametrize(
    ("facts", "guide", "answer"),
    [
        ((f"{FACT} [1]", OTHER_FEE.upper()), OTHER_FEE, f"{FACT} The guide says 40. [1][2]"),
        ((FACT,), OTHER_FEE, f"{FACT} [1]"),
        ((FACT,), f"Fees at the counter. {FACT}", f"{FACT} [1][2]"),
        (("A wire is free on Sundays.",), OTHER_FEE, NO_ANSWER),
    ],
)
async def test_an_answer_that_names_no_passage_cites_those_its_copied_statements_are_in(
    engine: AsyncEngine, tenant: str, tmp_path: Path, *, facts: Sequence[str], guide: str, answer: str
) -> None:
    """A model that leaves the numbers out still copies what it answered from. A statement no passage holds cites
    nothing, so that answer stays withheld; one that two pages hold cites both."""
    chat = ScriptedChat(says=FACT, facts=facts, other="The guide says 40." if len(facts) > 1 else None)
    got = await ask(engine, tenant, tmp_path, chat, pages=(("Wire fees", FACT), ("Branch guide", guide)))
    assert got["answer"] == answer, got["answer"]


async def test_an_answer_the_model_says_is_about_another_subject_is_declined_though_it_cites(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(found=False))
    assert got["answer"] == NO_ANSWER and got["noAnswer"] is True and got["citations"] == [], got


async def test_a_not_found_verdict_declines_even_when_the_base_lets_uncited_answers_through(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(found=False), answer={"withholdUncited": False})
    assert got["noAnswer"] is True and got["citations"] == [], got


async def test_an_answer_that_names_a_gap_beside_a_listed_citation_keeps_the_fact(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    said = f"{FACT} I could not find a fee for wires sent in euros."
    got = await ask(engine, tenant, tmp_path, ScriptedChat(names_passages=True, says=said))
    assert got["answer"].startswith(f"{FACT[:-1]} [1].") and "noAnswer" not in got, got


async def test_an_answer_saying_the_knowledge_does_not_specify_is_declined_though_the_model_found_it(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    said = "The knowledge provided does not specify who runs the ticket handling service."
    got = await ask(engine, tenant, tmp_path, ScriptedChat(says=said))
    assert got["noAnswer"] is True and got["citations"] == [] and "[1]" not in got["answer"], got


async def test_a_refusal_that_lists_passages_in_cited_is_declined_not_marked_with_them(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    chat = ScriptedChat(names_passages=True, says="I could not find that in the documents.")
    got = await ask(engine, tenant, tmp_path, chat)
    assert got["answer"] == NO_ANSWER and got["noAnswer"] is True and got["citations"] == [], got


async def test_a_base_saved_before_the_subject_check_reads_it_on_and_keeps_it_on_after_another_answer_change(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path)) as client:
        kb = data(
            await client.post("/v1/knowledge-bases", json={"name": "Branch", "owner": "james@harborpine.example"}), 201
        )
        # The answer section as a base stored it before the subject check existed.
        old = {"shape": "answer_with_citations", "withholdUncited": True, "noAnswerMessage": NO_ANSWER}
        async with engine.begin() as c:
            row = (await c.execute(sa.select(kb_bases.c.settings).where(kb_bases.c.id == kb["id"]))).scalar_one()
            await c.execute(
                sa.update(kb_bases).where(kb_bases.c.id == kb["id"]).values(settings={**row, "answer": old})
            )
        assert data(await client.get(f"/v1/knowledge-bases/{kb['id']}"))["answer"]["declineOtherSubjects"] is True
        data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json={"answer": {"withholdUncited": False}}))
        assert data(await client.get(f"/v1/knowledge-bases/{kb['id']}"))["answer"]["declineOtherSubjects"] is True


@pytest.mark.parametrize(
    ("chat", "shape", "says", "cited"),
    [
        (ScriptedChat(cite=False, says=f"{FACT} [2]"), "answer_with_citations", "[2]", [False, True]),
        (ScriptedChat(), "chunks", "[2]", [False, False]),
        (ScriptedChat(down=True), "answer_with_citations", "could not be reached", [False, False]),
    ],
    ids=["written", "chunks-shape", "model-down"],
)
async def test_the_reply_marks_the_passages_the_written_answer_cites_and_no_others(
    *, engine: AsyncEngine, tenant: str, tmp_path: Path, chat: ScriptedChat, shape: str, says: str, cited: list[bool]
) -> None:
    """Two passages match and the answer cites the second. Both passages hold a "[2]" of their own, so a base that
    returns chunks shows one in its answer though nothing was written."""
    pages = [(f"Wire fees {n}", f"See note [2]. The international wire fee is {n}5 dollars.") for n in (3, 4)]
    got = await ask(engine, tenant, tmp_path, chat, answer={"shape": shape}, pages=pages)
    assert says in got["answer"], got["answer"]
    assert [c.get("cited") for c in got["citations"]] == cited, got["citations"]
    assert [c.get("cited") for c in got["chunks"]] == cited, got["chunks"]


STEPS = {"rewrite": "rewrite", "rerank": True, "queryModel": "query"}
ONE_CALL = {"calls": 1, "inputTokens": 40, "outputTokens": 9, "model": "query"}


async def test_a_test_questions_cost_names_each_step_that_asked_a_model(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(), retrieval=STEPS)
    assert got["cost"] == {"embeddingTokens": 0, "rewrite": ONE_CALL, "rerank": ONE_CALL, "answer": ONE_CALL}, got


async def test_a_step_that_asked_no_model_is_left_out_of_the_cost(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    got = await ask(engine, tenant, tmp_path, ScriptedChat(), retrieval={**STEPS, "rewrite": "off"})
    assert set(got["cost"]) == {"embeddingTokens", "rerank", "answer"}, got["cost"]


@pytest.mark.parametrize("chat", [{"silent": "answer"}, {"late": "answer"}], ids=["no count", "late reply"])
async def test_a_model_call_with_no_token_count_is_counted_as_unreported(
    engine: AsyncEngine, tenant: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chat: dict[str, Any]
) -> None:
    monkeypatch.setenv("OPS_KB_ANSWER_WAIT_S", "1")
    got = await ask(engine, tenant, tmp_path, ScriptedChat(**chat), retrieval=STEPS)
    assert got["cost"]["answer"] == {**ONE_CALL, "inputTokens": 0, "outputTokens": 0, "unreported": 1}, got["cost"]
    assert got["cost"]["rerank"] == ONE_CALL, got["cost"]
