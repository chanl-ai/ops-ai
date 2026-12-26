"""The people directory behind an owner's name must never hold or break a knowledge page: a platform-service that
accepts the connection and never answers delaying every list by its timeout and tries, and one that answers in a shape
kb-service does not know failing the page with a 500. Either way the page answers with the stored owner."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import ServiceClient, dev_service_signer
from ops_kb.app import platform_people
from ops_kb.people import PlatformPeople
from ops_service_kit.settings import Settings

from .conftest import kb_client
from .test_bases_and_sources import data


async def test_a_platform_that_never_answers_delays_a_page_by_one_short_wait(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = 0

    async def hold(_r: asyncio.StreamReader, _w: asyncio.StreamWriter) -> None:
        nonlocal asked
        asked += 1
        await asyncio.sleep(60)

    async with kb_client(engine, tenant) as setup:
        data(await setup.post("/v1/knowledge-bases", json={"name": "Held by id", "owner": "usr_builder"}), 201)
    server = await asyncio.start_server(hold, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    # The internal port is named too: with a public address set and no internal one, the app has nowhere to audit to.
    monkeypatch.setenv("OPS_PLATFORM_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("OPS_PLATFORM_INTERNAL_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("OPS_KB_PEOPLE_TIMEOUT_S", "0.3")
    people = platform_people(Settings())
    assert people is not None
    try:
        async with kb_client(engine, tenant, people=people) as c:
            listed = data(await asyncio.wait_for(c.get("/v1/knowledge-bases"), 5))["data"]
    finally:
        server.close()
    assert [(b["owner"], b["ownerName"]) for b in listed] == [("usr_builder", "usr_builder")]
    assert asked == 1, "one try, not the endpoint's retries"


async def test_a_directory_answer_in_an_unknown_shape_leaves_the_stored_owner_shown(
    engine: AsyncEngine, tenant: str
) -> None:
    def odd(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"id": "usr_builder"}])

    http = httpx.AsyncClient(transport=httpx.MockTransport(odd), base_url="http://platform")
    people = PlatformPeople(ServiceClient(http, dev_service_signer(), "kb", "platform", ["settings:view"]))
    async with kb_client(engine, tenant) as setup:
        data(await setup.post("/v1/knowledge-bases", json={"name": "Held by id", "owner": "usr_builder"}), 201)
    async with kb_client(engine, tenant, people=people) as c:
        listed = data(await c.get("/v1/knowledge-bases"))["data"]
    assert [(b["owner"], b["ownerName"]) for b in listed] == [("usr_builder", "usr_builder")]
