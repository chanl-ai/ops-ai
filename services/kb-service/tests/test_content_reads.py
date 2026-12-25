"""Who may read a base, by failure mode: a person refused search on a base (no knowledge.view, as a chat user) still
reading it another way: a document's text, its pieces, its card, the document a citation opens, the Playground's
query, the FAQ drafts that quote it, or the lists and details that name its documents, files, sources, runs and
owners. Each route answers as search does: 403 `role_required`. The control is a viewer of the same team, whom none
of them refuses."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM

from .conftest import sync_run
from .test_bases_and_sources import data
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]

TEAM = DEV_TEAM
PAGE = {"title": "Travel policy", "text": "## Lodging\n\nThe nightly lodging cap is 180 dollars."}

ROUTES: dict[str, tuple[str, str]] = {
    "text": ("GET", "/v1/items/{item}/text"),
    "pieces": ("GET", "/v1/items/{item}/chunks"),
    "citation": ("GET", "/v1/items/{item}"),
    "card": ("GET", "/v1/items/{item}/card"),
    "query": ("POST", "/v1/knowledge-bases/{kb}/query"),
    "answers": ("POST", "/v1/knowledge-bases/answers"),
    "drafts": ("GET", "/v1/knowledge-changes?view=all&kbId={kb}"),
    "draft": ("GET", "/v1/knowledge-changes/{change}"),
    "bases": ("GET", "/v1/knowledge-bases"),
    "base options": ("GET", "/v1/knowledge-bases/options"),
    "base": ("GET", "/v1/knowledge-bases/{kb}"),
    "documents": ("GET", "/v1/knowledge-bases/{kb}/documents"),
    "sources": ("GET", "/v1/sources"),
    "plugin sources": ("GET", "/v1/sources/from-plugin?plugin=sharepoint"),
    "source": ("GET", "/v1/sources/{source}"),
    "removed addresses": ("GET", "/v1/sources/{source}/tombstones"),
    "ai estimate": ("GET", "/v1/sources/{source}/ai-estimate"),
    "runs": ("GET", "/v1/sources/{source}/runs"),
    "source documents": ("GET", "/v1/sources/{source}/items"),
    "run": ("GET", "/v1/sync-runs/{run}"),
    "jobs": ("GET", "/v1/jobs"),
    "job": ("GET", "/v1/jobs/kb:{run}"),
    "source kinds": ("GET", "/v1/knowledge/source-kinds"),
    "lookups": ("GET", "/v1/knowledge/lookups"),
}


async def _base_with_a_page(client: httpx.AsyncClient) -> dict[str, str]:
    """A base of the dev team with one indexed page, made by the dev user, and the ids its routes take."""
    kb = data(
        await client.post("/v1/knowledge-bases", json={"name": "Travel", "owner": "james@harborpine.example"}), 201
    )
    page = data(await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=PAGE), 201)
    assert page["status"] == "indexed", page
    source = data(await client.get(f"/v1/knowledge-bases/{kb['id']}"))["sources"][0]["sourceId"]
    run = (await sync_run(client, source, json={}))["id"]
    # No draft is needed to show the refusal: the check runs before the draft is looked up.
    return {"kb": kb["id"], "item": page["id"], "source": source, "run": run, "change": "kch_missing"}


async def _call(c: httpx.AsyncClient, route: str, ids: dict[str, str]) -> httpx.Response:
    method, path = ROUTES[route]
    url = path.format(**ids)
    if method == "POST":
        # The answer over several bases names them in its body; query names its base in the path.
        named = {"kbIds": [ids["kb"]]} if route == "answers" else {}
        return await c.post(url, json={"question": "lodging cap", **named})
    return await c.get(url)


@pytest.mark.parametrize("route", list(ROUTES))
async def test_a_person_refused_search_cannot_read_the_base_another_way(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient, route: str
) -> None:
    ids = await _base_with_a_page(client)
    async with _signed_in(engine, tenant, "lena@harborpine.example", TEAM, {TEAM: "chat_user"}) as lena:
        searched = await lena.post("/v1/knowledge-bases/search", json={"kbIds": [ids["kb"]], "question": "lodging cap"})
        assert searched.status_code == 403 and searched.json()["error"]["code"] == "role_required", searched.text
        r = await _call(lena, route, ids)
        assert r.status_code == 403 and r.json()["error"]["code"] == "role_required", (route, r.status_code, r.text)
    # The control: a viewer of the team reads the same route (the made-up draft id is not found, not refused).
    async with _signed_in(engine, tenant, "ravi@harborpine.example", TEAM, {TEAM: "viewer"}) as ravi:
        ok = await _call(ravi, route, ids)
        assert ok.status_code == (404 if route == "draft" else 200), (route, ok.text)


WRITES: dict[str, tuple[str, str, str]] = {
    "base edit": ("PATCH", "/v1/knowledge-bases/{kb}", "kb_missing0"),
    "document delete": ("DELETE", "/v1/items/{item}", "item_missing0"),
    "source sync": ("POST", "/v1/sources/{source}/sync", "src_missing0"),
}


@pytest.mark.parametrize("route", list(WRITES))
async def test_a_refused_write_answers_as_a_made_up_id_does(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient, route: str
) -> None:
    """A person refused search learns nothing from a write either: a real id answers exactly as a made-up one, so
    the refusal never names the base, document or source."""
    ids = await _base_with_a_page(client)
    method, path, missing = WRITES[route]
    key = path.split("{")[1].split("}")[0]
    async with _signed_in(engine, tenant, "lena@harborpine.example", TEAM, {TEAM: "chat_user"}) as lena:
        body = {"name": "Renamed"} if method == "PATCH" else ({} if method == "POST" else None)
        real = await lena.request(method, path.format(**ids), json=body)
        made_up = await lena.request(method, path.format(**{**ids, key: missing}), json=body)

    def seen(r: httpx.Response) -> tuple[int, str, str]:
        error = r.json()["error"]
        return r.status_code, error["code"], error["message"]

    assert seen(real) == seen(made_up), (real.text, made_up.text)
    assert "Travel" not in real.text, real.text
