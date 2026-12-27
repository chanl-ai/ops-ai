"""A caller of `search_knowledge` reads only the knowledge bases it was given, by failure mode: a service that forgets
to say which bases it was given searches them all; the model's arguments name a base outside the grant; and an MCP
link reads a team base it was not made with. The grant travels beside the arguments, as `context.knowledgeBases`,
and on a link as its `knowledgeBases`. kb-service is faked on the two routes the tool calls."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from functools import partial
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_access.catalogue import encode_grid
from ops_identity import dev_service_signer
from ops_identity.acting_for import ACTING_FOR_KIND, HeldAccess
from ops_policy import mint
from ops_tools.code_runs import CodeExecutor, code_signer
from ops_tools.knowledge_tools import GRANT_GONE, NO_GRANT, KnowledgeGrant
from ops_tools.modules.seed import load
from ops_tools.store.modules import ModuleStore
from ops_tools.tools import LocalToolRunner, ToolCaller

from . import conftest
from .conftest import build_app, opa_client, service_headers
from .test_knowledge_tool import BASES, OPS, FakeKb

# pyright: reportPrivateUsage=false
from .test_mcp_links import RunAgents, _rest, _rest_principal, _session
from .test_mcp_platform_tools import TEAM, People, Stack, _stack

GIVEN, OTHER = "kb_policies", "kb_hr"
OTHER_NAME = "Salary bands"
TEAM_BASES = [{"id": GIVEN, "name": "Card policies"}, {"id": OTHER, "name": OTHER_NAME}]


@pytest.fixture
def kb(monkeypatch: pytest.MonkeyPatch) -> FakeKb:
    """The team has two bases, and every gateway app this test builds searches them through the fake."""
    fake = FakeKb()
    monkeypatch.setitem(BASES, OPS, TEAM_BASES)
    monkeypatch.setitem(BASES, TEAM, TEAM_BASES)
    monkeypatch.setattr(conftest, "LocalToolRunner", partial(LocalToolRunner, knowledge=fake.tool()))
    return fake


def searched(kb: FakeKb) -> set[str]:
    return {k for asked in kb.asked for k in asked["kbIds"]}


@pytest.fixture
async def gateway(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]], kb: FakeKb
) -> AsyncIterator[Any]:
    """`/v1/calls` as a service caller of the tenant reaches it; `granted` None sends no context at all."""
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    async with opa_client() as opa:
        app = build_app(engine, seed, tenant, opa=opa)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools") as client,
        ):

            async def call(
                key: str, arguments: dict[str, Any], granted: list[str] | None, acting_for: str | None = None
            ) -> httpx.Response:
                body: dict[str, Any] = {
                    "tool": "search_knowledge",
                    "input": {"query": "salary bands", **arguments},
                    "key": key,
                    "runContext": {"thread": f"gth_{tenant}", "step": key, "act": "test"},
                }
                if granted is not None:
                    body["context"] = {"knowledgeBases": granted}
                headers = service_headers(tenant, team=OPS) | ({"X-Acting-For": acting_for} if acting_for else {})
                return await client.post("/v1/calls", json=body, headers=headers)

            yield call


async def test_a_service_call_that_names_no_grant_searches_nothing(gateway: Any, kb: FakeKb) -> None:
    refused = await gateway("s1", {"collections": [OTHER]}, None)
    assert kb.asked == [], kb.asked
    assert "Name the knowledge bases this call may search" in refused.text, refused.text


async def test_a_base_outside_the_grant_is_not_found_whatever_the_arguments_say(gateway: Any, kb: FakeKb) -> None:
    named = await gateway("s1", {"collections": [OTHER]}, [GIVEN])
    everything = await gateway("s2", {"allTeamKnowledgeBases": True}, [GIVEN])
    own = await gateway("s3", {"collections": [GIVEN]}, [GIVEN])
    assert named.json()["data"]["output"]["error"]["status"] == 404 and OTHER_NAME not in named.text, named.text
    assert OTHER not in searched(kb), (everything.text, kb.asked)
    assert own.status_code == 200 and own.json()["data"]["ok"] is True, own.text
    assert GIVEN in searched(kb), kb.asked


@pytest.mark.parametrize("order", [1, -1])
async def test_a_grant_by_a_name_two_bases_share_asks_for_an_id(
    gateway: Any, kb: FakeKb, monkeypatch: pytest.MonkeyPatch, order: int
) -> None:
    """Whichever of the two is listed first. A name written as one of them is, letter for letter, means that one."""
    shared = [{"id": GIVEN, "name": "Rates"}, {"id": OTHER, "name": "rates"}]
    monkeypatch.setitem(BASES, OPS, shared[::order])
    either = await gateway("n1", {"collections": ["RATES"]}, ["RATES"])
    assert kb.asked == [] and GIVEN in either.text and OTHER in either.text, (either.text, kb.asked)
    await gateway("n2", {"collections": ["rates"]}, ["rates"])
    assert searched(kb) == {OTHER}, kb.asked


async def test_a_grant_whose_bases_are_gone_says_so(gateway: Any, kb: FakeKb) -> None:
    gone = await gateway("g1", {"collections": ["kb_gone"]}, ["kb_gone"])
    error = gone.json()["data"]["output"]["error"]
    assert (error["status"], error["message"]) == (403, GRANT_GONE) and kb.asked == [], gone.text


async def test_a_person_who_may_only_chat_is_answered_from_the_bases_the_agent_was_given(
    gateway: Any, kb: FakeKb, tenant: str
) -> None:
    """The agent's search reads what the team gave the agent, whoever chats with it: the person the call acts for holds
    no knowledge cell, and the passages still come back."""
    chat_only: HeldAccess = {
        "roles": {OPS: "chatter"},
        "access": {OPS: ["chatter"]},
        "grids": {"chatter": encode_grid([("chat", "run", "all"), ("chat", "view", "own")])},
    }
    claims = {
        "sub": "usr_lena",
        "email": "lena@bank.test",
        "name": "Lena",
        "tenant_id": tenant,
        "team_id": OPS,
        "kind": ACTING_FOR_KIND,
        "act": {"sub": "service:agents"},
        "aud": "tools",
        **chat_only,
    }
    lena = mint(claims, dev_service_signer(), ttl_s=300)
    own = await gateway("p1", {"collections": [GIVEN]}, [GIVEN], lena)
    other = await gateway("p2", {"collections": [OTHER]}, [GIVEN], lena)
    assert own.status_code == 200, own.text
    assert [p["text"] for p in own.json()["data"]["output"]["passages"]] == ["File within 120 days."], own.text
    assert OTHER_NAME not in other.text and "passages" not in other.text, other.text
    assert searched(kb) == {GIVEN}, kb.asked


@pytest.fixture
async def stack(
    *,
    engine: AsyncEngine,
    seed: dict[str, Any],
    tenant: str,
    catalog_tools: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    kb: FakeKb,
) -> AsyncIterator[Stack]:
    monkeypatch.setenv("OPS_TOOLS_PUBLIC_URL", "https://ops.bank.test/api/tools")
    monkeypatch.setattr(People, "principal", _rest_principal)
    async for s in _stack(
        engine=engine, seed=seed, tenant=tenant, catalog=catalog_tools, monkeypatch=monkeypatch, agents=RunAgents()
    ):
        yield s


async def test_an_mcp_link_reads_only_the_bases_it_was_made_with(stack: Stack, kb: FakeKb) -> None:
    async with _rest(stack, "linker") as rest:
        link = await rest.post(
            "/v1/mcp-links",
            json={
                "name": "Policy lookups",
                "tools": [{"id": "search_knowledge", "label": "Search knowledge"}],
                "knowledgeBases": [GIVEN],
            },
        )
    assert link.status_code == 201, link.text
    path = f"/mcp/{TEAM}/policy-lookups"
    async with stack.app.router.lifespan_context(stack.app), _session(stack, "linker", path) as c:
        other = await c.call_tool("search_knowledge", {"query": "salary bands", "collections": [OTHER]})
        everything = await c.call_tool("search_knowledge", {"query": "salary bands", "allTeamKnowledgeBases": True})
        await c.call_tool("search_knowledge", {"query": "salary bands", "collections": [GIVEN]})
    assert "not_found" in str(other) and OTHER_NAME not in str(other), other
    assert searched(kb) == {GIVEN}, (everything, kb.asked)


async def test_an_mcp_link_made_with_no_bases_searches_nothing(stack: Stack, kb: FakeKb) -> None:
    async with _rest(stack, "linker") as rest:
        link = await rest.post(
            "/v1/mcp-links",
            json={"name": "No bases", "tools": [{"id": "search_knowledge", "label": "Search knowledge"}]},
        )
    assert link.status_code == 201, link.text
    path = f"/mcp/{TEAM}/no-bases"
    async with stack.app.router.lifespan_context(stack.app), _session(stack, "linker", path) as c:
        named = await c.call_tool("search_knowledge", {"query": "salary bands", "collections": [GIVEN]})
        everything = await c.call_tool("search_knowledge", {"query": "salary bands", "allTeamKnowledgeBases": True})
    assert kb.asked == [], (named, everything, kb.asked)
    assert NO_GRANT in str(named) and NO_GRANT in str(everything), (named, everything)


async def test_a_code_run_s_own_search_reads_only_what_the_run_was_given(
    engine: AsyncEngine, seed: dict[str, Any], tenant: str, catalog_tools: list[dict[str, Any]], kb: FakeKb
) -> None:
    """The function's `ops.call` comes back on its own route with the run's token, which carries the bases the call
    that started the run was given; a run given none has none."""
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    code = CodeExecutor(None, code_signer("test-secrets-key"))
    operation: Any = {"name": "lookup", "access": "read"}
    function: Any = {"source": "def main(i): ...", "bindings": ["search_knowledge"]}

    def token(key: str, grant: KnowledgeGrant | None) -> str:
        caller = ToolCaller(tenant_id=tenant, team_id=OPS, sub="service:agents", kind="service", grant=grant)
        return code.token(operation, function, caller, key, "test", module_team=OPS)

    async with opa_client() as opa:
        app = build_app(engine, seed, tenant, opa=opa, code=code)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools") as client,
        ):

            async def search(run: str, collection: str) -> httpx.Response:
                return await client.post(
                    "/v1/code-runs/calls",
                    json={"tool": "search_knowledge", "input": {"query": "salary bands", "collections": [collection]}},
                    headers={**service_headers(tenant, "runner", ["tools:run"], team=OPS), "X-Code-Run": run},
                )

            nothing = await search(token("run-none", None), GIVEN)
            assert kb.asked == [] and NO_GRANT in nothing.text, (nothing.text, kb.asked)
            given = token("run-given", KnowledgeGrant((GIVEN,)))
            other = await search(given, OTHER)
            own = await search(given, GIVEN)
    assert "not_found" in other.text and OTHER_NAME not in other.text, other.text
    assert own.status_code == 200 and own.json()["data"]["ok"] is True, own.text
    assert searched(kb) == {GIVEN}, kb.asked
