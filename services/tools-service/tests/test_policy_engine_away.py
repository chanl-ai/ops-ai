"""A tool call while the policy engine cannot be asked, by failure mode: a plain 500; a call that is missing from the
call log, or logged as a decision against it; an approval, or a question whether a call may run, answered as refused;
and an assistant's tool call or prompt that ends as an error with no reason."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast

import httpx
import pytest
import sqlalchemy as sa
from mcp.shared.exceptions import MCPError
from mcp_types import INTERNAL_ERROR
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.modules.seed import load
from ops_tools.opa import DECISION, OpaClient
from ops_tools.store.calls import gateway_calls
from ops_tools.store.modules import ModuleStore

from .conftest import build_app, opa_client, owner_headers
from .test_mcp_server import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]  (the fixture)

UNAVAILABLE = (503, "policy_engine_unavailable")


class Away(httpx.AsyncBaseTransport):
    """The tests' OPA, whose decisions fail with `error`, raised or answered as a status, while it is set; the start-up
    writes go through."""

    def __init__(self, opa: httpx.AsyncClient) -> None:
        self.opa = opa
        self.error: type[httpx.TransportError] | int | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.error is not None and request.url.path == DECISION:
            if isinstance(self.error, int):
                return httpx.Response(self.error, request=request)
            raise self.error("the policy engine is away", request=request)
        return await self.opa.request(
            request.method, request.url.path, content=await request.aread(), headers={"Content-Type": "text/plain"}
        )


@asynccontextmanager
async def _away_opa() -> AsyncGenerator[tuple[Away, httpx.AsyncClient]]:
    async with opa_client() as real:
        away = Away(real)
        async with httpx.AsyncClient(transport=away, base_url="http://opa") as opa:
            yield away, opa


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectError, 503])
async def test_a_write_is_refused_as_unavailable_and_the_same_call_runs_once_the_engine_answers(
    engine: AsyncEngine,
    seed: dict[str, Any],
    tenant: str,
    catalog_tools: list[dict[str, Any]],
    error: type[httpx.TransportError] | int,
) -> None:
    await load(ModuleStore(engine), seed, tenant_id=tenant, now=datetime.now(UTC), catalog=catalog_tools)
    async with _away_opa() as (away, opa):
        app = build_app(engine, seed, tenant, opa=opa)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://tools"
            ) as client,
        ):
            headers = await owner_headers(engine, tenant, "open_case")
            write = {"tool": "open_case", "input": {"subject": "Card stopped"}, "key": "k1", "runContext": {}}
            away.error = error
            r = await client.post("/v1/calls", json=write, headers=headers)
            assert (r.status_code, r.json()["error"]["code"]) == UNAVAILABLE, r.text
            async with engine.connect() as c:
                rows = (await c.execute(sa.select(gateway_calls).filter_by(tenant_id=tenant))).all()
            assert [(row.outcome, row.error["code"]) for row in rows] == [("refused", UNAVAILABLE[1])], rows
            away.error = None
            again = await client.post("/v1/calls", json=write, headers=headers)
            assert again.json()["data"]["decision"] == "allow", again.text


async def test_an_assistant_reads_that_the_call_did_not_run(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def away(self: OpaClient, query: Any) -> Any:
        raise httpx.ReadTimeout("the policy engine is away")

    async with stack.running(), stack.http("ok_lending") as http, stack.client(http, "/mcp/team_lending") as c:
        monkeypatch.setattr(OpaClient, "_decide", away)
        before = len(stack.received)
        out = await c.call_tool("lookup_case", {"caseId": "C-1"})
    assert out.is_error and cast(dict[str, Any], out.structured_content)["code"] == UNAVAILABLE[1], out
    assert len(stack.received) == before, "the app was called without a decision"


@pytest.mark.parametrize("ask", ["list", "get"])
async def test_an_assistant_reads_why_the_prompts_are_not_there(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    ask: str,
) -> None:
    async def away(self: OpaClient, query: Any) -> Any:
        raise httpx.ReadTimeout("the policy engine is away")

    async with stack.running(), stack.http("ok_lending") as http, stack.client(http, "/mcp/team_lending") as c:
        monkeypatch.setattr(OpaClient, "_decide", away)
        with pytest.raises(MCPError, match=f"^{UNAVAILABLE[1]}: ") as raised:
            await (c.list_prompts() if ask == "list" else c.get_prompt("sales-prepare-meeting", {}))
    assert raised.value.error.code == INTERNAL_ERROR, "the assistant's arguments are not at fault"
