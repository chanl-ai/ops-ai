"""Who may read a base's content, by failure mode: a person refused search on a base (no knowledge.view, as a chat
user) still reading the same text through a document's text, its pieces, the document a citation opens, the
Playground's query or the FAQ drafts that quote it. Each route answers as search does: 403 `role_required`. The
control is a viewer of the same team, who reads every one of them."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM

from .test_bases_and_sources import data
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]

TEAM = DEV_TEAM
PAGE = {"title": "Travel policy", "text": "## Lodging\n\nThe nightly lodging cap is 180 dollars."}

ROUTES: dict[str, tuple[str, str]] = {
    "text": ("GET", "/v1/items/{item}/text"),
    "pieces": ("GET", "/v1/items/{item}/chunks"),
    "citation": ("GET", "/v1/items/{item}"),
    "query": ("POST", "/v1/knowledge-bases/{kb}/query"),
    "drafts": ("GET", "/v1/knowledge-changes?view=all&kbId={kb}"),
}


async def _base_with_a_page(client: httpx.AsyncClient) -> tuple[str, str]:
    """A base of the dev team with one indexed page, made by the dev user."""
    kb = data(
        await client.post("/v1/knowledge-bases", json={"name": "Travel", "owner": "james@harborpine.example"}), 201
    )
    page = data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=PAGE), 201)
    assert page["status"] == "indexed", page
    return kb["id"], page["id"]


async def _call(c: httpx.AsyncClient, route: str, kb: str, item: str) -> httpx.Response:
    method, path = ROUTES[route]
    url = path.format(kb=kb, item=item)
    if method == "POST":
        return await c.post(url, json={"question": "lodging cap"})
    return await c.get(url)


@pytest.mark.parametrize("route", list(ROUTES))
async def test_a_person_refused_search_cannot_read_the_base_another_way(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient, route: str
) -> None:
    kb, item = await _base_with_a_page(client)
    async with _signed_in(engine, tenant, "lena@harborpine.example", TEAM, {TEAM: "chat_user"}) as lena:
        searched = await lena.post("/v1/knowledge-bases/search", json={"kbIds": [kb], "question": "lodging cap"})
        assert searched.status_code == 403 and searched.json()["error"]["code"] == "role_required", searched.text
        r = await _call(lena, route, kb, item)
        assert r.status_code == 403 and r.json()["error"]["code"] == "role_required", (route, r.status_code, r.text)
    # The control: a viewer of the team reads the same route.
    async with _signed_in(engine, tenant, "ravi@harborpine.example", TEAM, {TEAM: "viewer"}) as ravi:
        ok = await _call(ravi, route, kb, item)
        assert ok.status_code == 200, (route, ok.text)
