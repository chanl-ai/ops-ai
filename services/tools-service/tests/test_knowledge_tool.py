"""The built-in Knowledge bases tool, `search_knowledge`, by failure mode: it searches another team's knowledge bases; a
knowledge base named by its name is not found; kb-service's outage reaches the agent as a crash or as no results; the
bases' answer settings kb-service sent are dropped; a call's collection, conditions and count never reach kb-service,
or a count kb-service refuses is sent on; kb-service saying that nothing answers never reaches the agent, nor does a
lane its search skipped; the agent is told nothing answers when part of the search did not run, or never to answer from
a weak passage that states the answer; and an install does not serve it. kb-service is faked on the two routes the tool
calls."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any, cast

import httpx
import pytest

from ops_identity import ServiceClient, dev_service_signer
from ops_service_kit.http import Json
from ops_tools.knowledge_tools import KnowledgeGrant, KnowledgeSearch
from ops_tools.registry import ToolRegistry

TENANT, OPS, RETAIL, DESK = "t_bank", "team_ops", "team_retail", "team_desk"
BASES = {
    OPS: [{"id": "kb_policies", "name": "Card policies"}],
    RETAIL: [{"id": "kb_retail", "name": "Retail"}],
    DESK: [{"id": "kb_fees", "name": "Fees"}, {"id": "kb_limits", "name": "Limits"}],
}
# What the agent is told when no passage was found, and when only weak ones were.
NOTHING = "Nothing in the knowledge bases answers this question."
WEAK = (
    "The passages listed are weak matches for this question. Answer from one only if it states the answer; otherwise "
    "say the knowledge bases do not hold it."
)


def _team(request: httpx.Request) -> str:
    body = request.headers["Authorization"].removeprefix("Bearer ").split(".")[1]
    return str(json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["team_id"])


@dataclass
class FakeKb:
    # What kb-service does in place of answering: a status and code to refuse with, or an error on the way.
    fails: tuple[int, str] | httpx.TransportError | None = None
    asked: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    # Each searched base's answer settings, as kb-service sends them beside the passages.
    answers: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    # What kb-service says of its passages: none of them answers the question (True), or one does (False).
    no_answer: bool = False
    # Whether kb-service found no passage at all.
    finds_nothing: bool = False
    # The lanes kb-service left out of the search, each with the reason.
    skipped: list[dict[str, str]] = field(default_factory=list[dict[str, str]])

    def handle(self, request: httpx.Request) -> httpx.Response:
        if isinstance(self.fails, httpx.TransportError):
            raise self.fails
        if self.fails is not None:
            status, code = self.fails
            return httpx.Response(status, json={"success": False, "error": {"code": code, "message": "No."}})
        team = _team(request)
        if request.url.path == "/v1/knowledge-bases/refs":
            return httpx.Response(200, json={"success": True, "data": BASES.get(team, [])})
        body = json.loads(request.content)
        self.asked.append({"team": team, **body})
        owned = {b["id"] for b in BASES.get(team, [])}
        found = {
            "itemId": "doc_1",
            "title": "Chargeback rules",
            "section": "4.2",
            "version": "v3",
            "page": 2,
            "pieceNumber": 4,
        }
        passages = [{**found, "text": "File within 120 days.", "kbId": k} for k in body["kbIds"] if k in owned]
        passages = [] if self.finds_nothing else passages
        answers = {"answers": {k: v for k, v in self.answers.items() if k in body["kbIds"]}} if self.answers else {}
        left_out = {s["lane"] for s in self.skipped}
        lanes = ["keyword", "meaning"]
        ran = {"asked": lanes, "ran": [x for x in lanes if x not in left_out], "skipped": self.skipped}
        reply = {"passages": passages, "noAnswer": self.no_answer, "lanes": ran, **answers}
        return httpx.Response(200, json={"success": True, "data": reply})

    def tool(self) -> KnowledgeSearch:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handle), base_url="http://kb")
        return KnowledgeSearch(ServiceClient(http, dev_service_signer(), "tools", "kb", ["knowledge:view"]))


async def test_a_search_names_its_bases_or_asks_for_the_whole_teams_explicitly() -> None:
    """A call naming no base searched every base of the team, so an agent or a workflow step that left them out read
    knowledge it was never given."""
    kb = FakeKb()
    refused = await kb.tool().run({"query": "How long to file a chargeback?"}, tenant=TENANT, team=OPS)
    assert not refused.ok and "Name the knowledge bases" in refused.output["error"]["message"], refused.output
    assert kb.asked == []


async def test_a_search_reads_only_the_calling_teams_knowledge_bases() -> None:
    kb = FakeKb()
    asked: Json = {"query": "How long to file a chargeback?", "allTeamKnowledgeBases": True}
    out = await kb.tool().run(asked, tenant=TENANT, team=OPS)
    assert out.ok, out.output
    assert [p["text"] for p in out.output["passages"]] == ["File within 120 days."]
    # A citation names the piece and its version as kb-service found them.
    assert [(p["pieceNumber"], p["version"]) for p in out.output["passages"]] == [(4, "v3")]
    sent = [{k: v for k, v in asked.items() if k != "deadlineMs"} for asked in kb.asked]
    assert sent == [{"team": OPS, "kbIds": ["kb_policies"], "question": "How long to file a chargeback?"}]


async def test_a_knowledge_base_is_named_by_its_name_and_another_teams_is_not_found() -> None:
    kb = FakeKb()
    named = await kb.tool().run({"query": "q", "collections": ["Card policies"]}, tenant=TENANT, team=OPS)
    assert named.ok and kb.asked[-1]["kbIds"] == ["kb_policies"], named.output
    other = await kb.tool().run({"query": "q", "collections": ["Retail"]}, tenant=TENANT, team=OPS)
    assert not other.ok and "Retail" in str(other.output), other.output


async def test_one_unknown_name_is_named_and_the_others_are_still_searched() -> None:
    kb = FakeKb()
    asked: Json = {"query": "q", "collections": ["Card policies", "Old name"]}
    out = await kb.tool().run(asked, tenant=TENANT, team=OPS)
    assert out.ok and kb.asked[-1]["kbIds"] == ["kb_policies"], out.output
    assert "Old name" in json.dumps(out.output), out.output


async def test_two_bases_with_one_name_are_refused_with_both_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    twice = [{"id": "kb_a", "name": "Fees"}, {"id": "kb_b", "name": "Fees"}]
    monkeypatch.setitem(BASES, OPS, twice)
    kb = FakeKb()
    out = await kb.tool().run({"query": "q", "collections": ["Fees"]}, tenant=TENANT, team=OPS)
    assert not out.ok and "kb_a" in str(out.output) and "kb_b" in str(out.output), out.output
    assert kb.asked == []


async def test_a_base_outside_the_grant_is_answered_as_one_that_does_not_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    team = [("kb_other_fees", "fees"), ("kb_fees", "Fees"), ("kb_limits", "Limits")]
    monkeypatch.setitem(BASES, OPS, [{"id": i, "name": n} for i, n in team])
    grant = KnowledgeGrant(("kb_fees",))

    async def answer(*names: str) -> tuple[bool, str, list[str]]:
        """What the caller is told, with its own word for the base taken out, and the bases searched."""
        kb = FakeKb()
        asked = cast(Json, {"query": "q", "collections": [*names]})
        out = await kb.tool().run(asked, tenant=TENANT, team=OPS, grant=grant)
        return out.ok, json.dumps(out.output).replace(names[-1], "<base>"), [i for a in kb.asked for i in a["kbIds"]]

    for before in ((), ("Fees",)):
        nobodys = await answer(*before, "Nobody's base")
        assert nobodys[2] == ["kb_fees"] * len(before), nobodys
        for name in ("kb_limits", "Limits", "kb_other_fees"):
            assert await answer(*before, name) == nobodys, name


async def test_the_calls_limit_filters_and_verified_only_reach_the_search() -> None:
    kb = FakeKb()
    filters: Json = {"match": "all", "conditions": [{"key": "product", "op": "eq", "value": "card"}]}
    wanted: dict[str, Any] = {"limit": 3, "filters": filters, "verifiedOnly": True}
    asked = cast(Json, {"query": "q", "collections": ["Card policies"]} | wanted)
    out = await kb.tool().run(asked, tenant=TENANT, team=OPS)
    assert out.ok, out.output
    assert {k: kb.asked[-1].get(k) for k in wanted} == wanted, kb.asked[-1]


@pytest.mark.parametrize(
    ("fails", "arguments", "status", "code"),
    [
        (httpx.ConnectError("refused"), {}, 503, "unavailable"),
        (httpx.ReadTimeout("late"), {}, 503, "unavailable"),
        ((500, "internal_error"), {}, 503, "unavailable"),
        # tools-service's own sign-in to kb-service, which is nobody's ask.
        ((401, "unauthenticated"), {}, 503, "unavailable"),
        ((422, "validation_error"), {}, 422, "validation_error"),
        ((403, "role_required"), {}, 403, "role_required"),
        (None, {"limit": 21}, 422, "invalid_input"),
        (None, {"collections": ["Nobody's base"]}, 404, "not_found"),
    ],
)
async def test_a_failed_search_says_by_its_code_whether_knowledge_was_down_or_refused_it(
    fails: tuple[int, str] | httpx.TransportError | None, arguments: dict[str, Any], status: int, code: str
) -> None:
    out = (
        await FakeKb(fails=fails)
        .tool()
        .run({"allTeamKnowledgeBases": True, "query": "q", **arguments}, tenant=TENANT, team=OPS)
    )
    assert not out.ok
    assert (out.output["error"]["status"], out.output["error"]["code"]) == (status, code), out.output


async def test_a_search_tells_kb_service_how_long_it_will_wait() -> None:
    """kb-service stops a rerank by the wait its caller has left; told nothing, it keeps its own longer one."""
    kb = FakeKb()
    out = await kb.tool().run({"query": "q", "collections": ["Card policies"]}, tenant=TENANT, team=OPS)
    assert out.ok, out.output
    wait = kb.asked[-1].get("deadlineMs")
    assert isinstance(wait, int) and 0 < wait <= 5000, kb.asked[-1]


async def test_a_search_of_all_the_teams_bases_passes_on_each_bases_answer_settings() -> None:
    """An agent told nothing of a base's answer settings cannot decline or cite as the base asks."""
    rule = {"shape": "answer_with_citations", "withholdUncited": True, "declineOtherSubjects": True}
    answers = {
        "kb_fees": {**rule, "noAnswerMessage": "Ask the payments desk."},
        "kb_limits": {**rule, "shape": "chunks", "noAnswerMessage": "Ask the branch."},
    }
    kb = FakeKb(answers=answers)
    out = await kb.tool().run({"query": "q", "allTeamKnowledgeBases": True}, tenant=TENANT, team=DESK)
    assert out.ok and kb.asked[-1]["kbIds"] == ["kb_fees", "kb_limits"], (out.output, kb.asked)
    assert out.output.get("answers") == answers, out.output


async def test_a_search_passes_on_its_collection_conditions_and_count() -> None:
    """The tool sent the bases, the question and its wait alone, so a call narrowed to one collection, to matching
    metadata or to a few passages searched everything and returned as many as the bases' settings say."""
    kb = FakeKb()
    filters: Json = {"match": "all", "conditions": [{"key": "region", "op": "is", "value": "emea"}]}
    asked: Json = {"query": "q", "collections": ["Card policies"], "collection": "warranty", "limit": 3}
    out = await kb.tool().run({**asked, "filters": filters}, tenant=TENANT, team=OPS)
    assert out.ok and len(kb.asked) == 1, (out.output, kb.asked)
    sent = {k: kb.asked[-1].get(k) for k in ("kbIds", "collection", "filters", "limit")}
    assert sent == {"kbIds": ["kb_policies"], "collection": "warranty", "filters": filters, "limit": 3}, kb.asked[-1]


async def test_an_agent_is_told_that_nothing_answers_beside_the_passages_found() -> None:
    """kb-service returns the weak passages it found and says none answers. The agent is told in words (`note`), only
    when kb-service says so, and the note on a knowledge base name nobody has stays beside it."""

    async def output(*names: str, no_answer: bool) -> dict[str, Any]:
        asked = cast(Json, {"query": "Who won the football match?", "collections": [*names]})
        out = await FakeKb(no_answer=no_answer).tool().run(asked, tenant=TENANT, team=OPS)
        assert out.ok and [p["text"] for p in out.output["passages"]] == ["File within 120 days."], out.output
        return out.output

    nothing = (await output("Card policies", no_answer=True)).get("note")
    assert isinstance(nothing, str) and len(nothing.split()) > 2, f"no words say that nothing answers: {nothing}"
    assert "note" not in await output("Card policies", no_answer=False)
    unknown = (await output("Card policies", "Old name", no_answer=False))["note"]
    both = (await output("Card policies", "Old name", no_answer=True))["note"]
    assert "Old name" in unknown and unknown in both and nothing in both, both


async def test_a_lane_kb_service_skipped_is_named_with_its_reason() -> None:
    """With the embedding model down a search reads the words alone, and the passages do not show it."""
    skipped = [{"lane": "meaning", "reason": "embedding_unavailable: provider_unavailable"}]
    asked: Json = {"query": "q", "collections": ["Card policies"]}
    partial = await FakeKb(skipped=skipped).tool().run(asked, tenant=TENANT, team=OPS)
    assert partial.ok and partial.output.get("skippedLanes") == skipped, partial.output
    whole = await FakeKb().tool().run(asked, tenant=TENANT, team=OPS)
    assert whole.ok and "skippedLanes" not in whole.output, whole.output


async def test_the_note_fits_what_was_found_and_whether_the_whole_search_ran() -> None:
    """A weak passage may still state the answer, so an agent told never to answer from one refused questions its bases
    answer. With a lane skipped, nothing shows that the bases hold no answer: the lane left out may hold it."""
    skipped = [{"lane": "meaning", "reason": "embedding_unavailable: provider_unavailable"}]
    asked: Json = {"query": "q", "collections": ["Card policies"]}

    async def note(kb: FakeKb) -> str:
        out = await kb.tool().run(asked, tenant=TENANT, team=OPS)
        assert out.ok and bool(out.output["passages"]) is not kb.finds_nothing, out.output
        return str(out.output.get("note", ""))

    assert await note(FakeKb(no_answer=True)) == WEAK
    assert NOTHING in await note(FakeKb(no_answer=True, finds_nothing=True))
    partial = await note(FakeKb(no_answer=True, skipped=skipped))
    assert "did not run" in partial and "only if it states the answer" in partial, partial
    assert NOTHING not in partial and "do not answer from them" not in partial, partial
    partial_empty = await note(FakeKb(no_answer=True, skipped=skipped, finds_nothing=True))
    assert "did not run" in partial_empty and NOTHING not in partial_empty, partial_empty
    assert await note(FakeKb(skipped=skipped)) == ""


@pytest.mark.parametrize("limit", [0, 21])
async def test_a_count_outside_1_to_20_is_refused_before_kb_service_is_asked(limit: int) -> None:
    kb = FakeKb()
    asked: Json = {"query": "q", "collections": ["Card policies"], "limit": limit}
    out = await kb.tool().run(asked, tenant=TENANT, team=OPS)
    assert not out.ok and "limit" in str(out.output.get("error")), f"a limit of {limit} gave {out.output}"
    assert kb.asked == [], f"a limit of {limit} was sent to kb-service: {kb.asked}"


async def test_every_install_serves_it(local_catalog: Any, store: Any, tenant: str) -> None:
    resolved = await ToolRegistry(local_catalog, store).resolve("search_knowledge", tenant_id=tenant, team_id=OPS)
    assert resolved is not None and resolved.access == "read" and resolved.executor == "local", resolved
