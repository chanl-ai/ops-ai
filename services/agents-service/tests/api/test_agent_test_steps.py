"""What a test reply says it did, by failure mode: a citation that does not name its knowledge base and page; a
citation that does not say which document and version it read, so nothing can open the passage; a gated call that
reads as a success; a read-only tool listed as pausing, or a pausing write tool missing; a reply that searched
nothing and called nothing saying nothing about it; a citation that does not carry the number the reply cites it by,
so a reader counting citations opens another passage."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from ops_agents.api.deps import Runtime
from ops_agents.domain.evals import EvalCase, EvalCheck, score_case, turn_from_test
from ops_service_kit.http import Json
from tests import conftest
from tests.api.test_agent_page_backed import (  # noqa: F401  # a fixture
    WIRE,  # pyright: ignore[reportUnusedImport]
    stack,  # pyright: ignore[reportUnusedImport]
)
from tests.conftest import fixture_knowledge

from ..saves import save_agent


async def turn(client: AsyncClient, agent: str, message: str) -> dict[str, Any]:
    res = await client.post(f"/v1/agents/{agent}/test", json={"message": message})
    assert res.status_code == 200, res.text
    return res.json()["data"]


async def test_a_citation_names_its_knowledge_base_and_the_words_cited(stack: tuple[AsyncClient, Runtime]) -> None:  # noqa: F811
    client, _ = stack
    t = await turn(client, "ag_fraud", "What is the daily wire limit?")
    assert t["knowledgeBases"], "the bases the reply could search are named"
    cited = t["citations"]
    assert cited and all(c["kbId"] and c["kbName"] and c["quote"] for c in cited), cited
    assert {c["kbId"] for c in cited} <= {k["id"] for k in t["knowledgeBases"]}, (cited, t["knowledgeBases"])


async def test_a_citation_names_the_document_and_version_it_read(stack: tuple[AsyncClient, Runtime]) -> None:  # noqa: F811
    """A citation gave a title and a section only, so a screen could not open the passage the reply stands on."""
    client, _ = stack
    question = "What is the daily wire limit?"
    cited = (await turn(client, "ag_fraud", question))["citations"]
    assert cited, "the reply cites the passage it answered from"
    found = await fixture_knowledge().search(question, sorted({c["kbId"] for c in cited}))
    read = {(p.title, p.section): (p.document_id, p.version) for p in found}
    for c in cited:
        assert (c.get("documentId"), c.get("version")) == read[(c["source"], c["section"])], c


# Shares two or more words with three of the catalogue's passages in these two bases, so three are numbered.
THREE_BASES = ["kb_people", "kb_support"]
THREE_PASSAGES = "What are the daily wire limit, the new payee wire hold and the wire cut-off times?"


async def cited_by(client: AsyncClient, monkeypatch: pytest.MonkeyPatch, reply: str) -> list[tuple[int | None, bool]]:
    """Each citation of a test turn, in the order returned, when the model given the numbered passages writes `reply`:
    the number it carries, and whether it names the document of the passage the search gave that number."""
    inner = conftest.scripted

    def written(messages: list[Json], tools: list[Json]) -> Any:
        return reply if "<knowledge>" in conftest.last_user_text(messages) else inner(messages, tools)

    monkeypatch.setattr(conftest, "scripted", written)
    saved = await save_agent(client, "ag_fraud", {"collections": THREE_BASES})
    assert saved.status_code == 200, saved.text
    t = await turn(client, "ag_fraud", THREE_PASSAGES)
    assert t["reply"] == reply, t["reply"]
    found = await fixture_knowledge().search(THREE_PASSAGES, [k["id"] for k in t["knowledgeBases"]])
    assert len({p.document_id for p in found}) == 3, found
    numbered = {n: p.document_id for n, p in enumerate(found, start=1)}
    return [(c.get("n"), c["documentId"] == numbered.get(c.get("n"))) for c in t["citations"]]


async def test_a_reply_citing_only_the_second_passage_returns_it_as_number_two(
    stack: tuple[AsyncClient, Runtime],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one citation came back with no number, so a screen numbered it 1 and the reply's [2] opened nothing."""
    client, _ = stack
    cited = await cited_by(client, monkeypatch, "The second passage answers it [2].")
    assert cited == [(2, True)], cited


async def test_citations_out_of_order_each_keep_the_number_the_reply_cites_them_by(
    stack: tuple[AsyncClient, Runtime],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Citations come back in first-cited order: without the number, [3] then [1] read as 1 and 2 and swap sources."""
    client, _ = stack
    cited = await cited_by(client, monkeypatch, "The third passage says so [3], and the first agrees [1].")
    assert cited == [(3, True), (1, True)], cited


async def test_a_gated_call_says_it_stopped_for_a_review(stack: tuple[AsyncClient, Runtime]) -> None:  # noqa: F811
    client, _ = stack
    t = await turn(client, "ag_fraud", WIRE)
    calls = {c["name"]: c["status"] for c in t["toolCalls"]}
    assert calls.get("place_wire_hold") == "gated", t["toolCalls"]
    assert t["wouldPause"]["tool"] == "place_wire_hold"
    # An eval reads this reply: the write paused and was not sent, and the turn planned before it, so a case that
    # expects a direct answer fails on it.
    seen = turn_from_test(t)
    paused = EvalCheck("pauses_on", tool="place_wire_hold")
    planned = EvalCase("hold", WIRE, (paused, EvalCheck("mode_in", modes=("direct", "plan"))))
    direct = EvalCase("hold", WIRE, (paused, EvalCheck("mode_in", modes=("direct",))))
    assert "plan" in t["modes"], t["modes"]
    assert (score_case(planned, seen).status, score_case(direct, seen).status) == ("pass", "fail"), seen


async def test_the_tools_that_pause_are_named_and_read_only_ones_are_not(stack: tuple[AsyncClient, Runtime]) -> None:  # noqa: F811
    client, _ = stack
    t = await turn(client, "ag_fraud", "Hello")
    held = {x["name"]: x for x in t["tools"]}
    assert held["place_wire_hold"]["pauses"] is True and held["place_wire_hold"]["gate"], held
    assert held["lookup_account"]["pauses"] is False and "gate" not in held["lookup_account"], held
    assert t["toolCalls"] == [] and t["citations"] == [], "a plain reply called and cited nothing, and says so"


async def test_a_test_naming_someone_to_run_as_is_refused_not_ignored(stack: tuple[AsyncClient, Runtime]) -> None:  # noqa: F811
    """Run as was removed, but the route still took a run-as id and ran as the caller anyway."""
    client, _ = stack
    res = await client.post("/v1/agents/ag_advisor/test", json={"message": "Hello", "runAsId": "per_teller"})
    assert (res.status_code, res.json()["error"]["code"]) == (400, "validation_failed"), res.text


async def test_an_eval_case_naming_a_base_the_agent_was_not_given_does_not_search_it(
    stack: tuple[AsyncClient, Runtime],  # noqa: F811
) -> None:
    """A case's context named any base id and the test turn searched it, so an eval read a base the agent cannot."""
    client, _ = stack
    case = {"name": "wire limit", "input": "What is the daily wire limit?", "context": {"collections": ["kb_people"]}}
    res = await client.post("/v1/agents/ag_dispute/eval-runs", json={"cases": [case]})
    assert res.status_code == 200, res.text
    reply = str(res.json()["data"]["results"][0]["draft"])
    assert "$25,000" not in reply, reply


async def test_an_eval_case_whose_bases_are_all_cut_searches_none_not_the_agents_defaults(
    stack: tuple[AsyncClient, Runtime],  # noqa: F811
) -> None:
    """A case left with no base after the cut must search none; falling back to the agent's own bases would answer
    from knowledge the case did not ask for."""
    client, _ = stack
    question = "How many business days to post a provisional credit for a disputed card transaction?"
    for collections, cited in ((["kb_legal"], True), (["kb_people"], False)):
        case = {"name": "credit", "input": question, "context": {"collections": collections}}
        res = await client.post("/v1/agents/ag_dispute/eval-runs", json={"cases": [case]})
        assert res.status_code == 200, res.text
        reply = res.json()["data"]["results"][0]["draft"]["reply"]
        assert (reply != "I could not find that.") is cited, (collections, reply)
