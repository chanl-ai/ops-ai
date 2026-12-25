"""A plugin's Python tool whose app answers 429, by failure mode: the seconds the app names in Retry-After are
dropped, so a reader can only guess how long to wait."""

from __future__ import annotations

from typing import cast

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_service_kit.http import Json
from ops_tools.executor import HttpExecutor
from ops_tools.plugins.executor import PluginExecutor
from ops_tools.store.modules import Module, ModuleStore, Operation

from .test_plugins import AllowAll, host, module_for


async def test_a_429_passes_on_the_wait_the_app_names(engine: AsyncEngine, store: ModuleStore, tenant: str) -> None:
    named: dict[str, str] = {"Retry-After": "7"}

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers=named, json={"error": "slow down"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    ex = PluginExecutor(host(engine, store), HttpExecutor(client, AllowAll()), b"k" * 32)  # type: ignore[arg-type]

    async def limited() -> Json:
        out = await ex.run(
            cast(Module, module_for(tenant)),
            cast(Operation, {"name": "desk_list_things"}),
            {},
            actor="t",
            environment="test",
            acting_for=None,
        )
        error = cast(Json, out.output["error"])
        assert not out.ok and error["code"] == "RATE_LIMITED", out
        return error

    assert (await limited()).get("retryAfterS") == 7
    named.clear()
    assert (await limited()).get("retryAfterS") is None
