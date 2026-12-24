"""The built-in Knowledge bases tool, `search_knowledge`, by failure mode: it searches another team's
knowledge bases; a knowledge base named by its name is not found; kb-service's outage reaches the agent as a crash or
as no results; and an install does not serve it. kb-service is faked on the two routes the tool calls."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any, cast

import httpx
import pytest

from ops_identity import ServiceClient, dev_service_signer
from ops_service_kit.http import Json
from ops_tools.knowledge_tools import KnowledgeSearch
from ops_tools.registry import ToolRegistry

TENANT, OPS, RETAIL = "t_bank", "team_ops", "team_retail"
BASES = {OPS: [{"id": "kb_policies", "name": "Card policies"}], RETAIL: [{"id": "kb_retail", "name": "Retail"}]}


def _team(request: httpx.Request) -> str:
    body = request.headers["Authorization"].removeprefix("Bearer ").split(".")[1]
    return str(json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["team_id"])


@dataclass
class FakeKb:
    down: bool = False
    asked: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            return httpx.Response(503, json={"success": False, "error": {"code": "unavailable", "message": "down"}})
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
        return httpx.Response(200, json={"success": True, "data": {"passages": passages}})

    def tool(self) -> KnowledgeSearch:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handle), base_url="http://kb")
        return KnowledgeSearch(ServiceClient(http, dev_service_signer(), "tools", "kb", ["knowledge:view"]))


async def test_a_search_names_its_bases_or_asks_for_the_whole_teams_explicitly() -> None:
    """A call naming no base searched every base of the team, so an agent or a workflow step that left them out read
    knowledge it was never given."""
    kb = FakeKb()
    refused = await kb.tool().run({"query": "How long to file a chargeback?"}, tenant=TENANT, team=OPS)
    assert not refused.ok and "Name the knowledge bases" in refused.output["error"], refused.output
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


async def test_the_calls_limit_filters_and_verified_only_reach_the_search() -> None:
    kb = FakeKb()
    filters: Json = {"match": "all", "conditions": [{"key": "product", "op": "eq", "value": "card"}]}
    wanted: dict[str, Any] = {"limit": 3, "filters": filters, "verifiedOnly": True}
    asked = cast(Json, {"query": "q", "collections": ["Card policies"]} | wanted)
    out = await kb.tool().run(asked, tenant=TENANT, team=OPS)
    assert out.ok, out.output
    assert {k: kb.asked[-1].get(k) for k in wanted} == wanted, kb.asked[-1]


async def test_kb_services_outage_is_a_tool_error_not_no_results() -> None:
    out = await FakeKb(down=True).tool().run({"query": "q"}, tenant=TENANT, team=OPS)
    assert not out.ok and "cannot be reached" in str(out.output["error"]), out.output


async def test_a_search_tells_kb_service_how_long_it_will_wait() -> None:
    """kb-service stops a rerank by the wait its caller has left; told nothing, it keeps its own longer one."""
    kb = FakeKb()
    out = await kb.tool().run({"query": "q", "collections": ["Card policies"]}, tenant=TENANT, team=OPS)
    assert out.ok, out.output
    wait = kb.asked[-1].get("deadlineMs")
    assert isinstance(wait, int) and 0 < wait <= 5000, kb.asked[-1]


async def test_every_install_serves_it(local_catalog: Any, store: Any, tenant: str) -> None:
    resolved = await ToolRegistry(local_catalog, store).resolve("search_knowledge", tenant_id=tenant, team_id=OPS)
    assert resolved is not None and resolved.access == "read" and resolved.executor == "local", resolved
