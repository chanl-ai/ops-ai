"""What a knowledge base answers from, by failure mode: a retired document keeping a live copy of its text out of
search."""

from __future__ import annotations

import httpx

from .conftest import sync_run
from .test_bases_and_sources import data
from .test_cleaning import html_file, source_in

OWNER = "james@harborpine.example"
SENTENCE = "The Rotterdam depot takes pallets from six in the morning until ten at night."
DEPOT = f"""<html><head><title>Depot opening</title></head><body>
<main><h1>Depot opening</h1><p>{SENTENCE}</p></main>
</body></html>""".encode()


async def _only_item(client: httpx.AsyncClient, source_id: str) -> dict[str, str]:
    [item] = data(await client.get(f"/v1/sources/{source_id}/items"))["data"]
    return item


async def test_a_retired_copy_does_not_hide_the_live_copy(client: httpx.AsyncClient) -> None:
    """A base reads two sources, the second set to leave out a page whose text the base already holds. A page in the
    first is retired, then the same page arrives in the second: the base answers from the second source's document,
    since a retired document holds no text for search to prefer."""
    kb = data(await client.post("/v1/knowledge-bases", json={"name": "Logistics", "owner": OWNER}), 201)
    old = await source_in(client, [kb["id"]], "Depot pages")
    new = await source_in(client, [kb["id"]], "Carrier handbook", cleaning={"duplicates": "skip"})
    await html_file(client, old["id"], "depot.html", DEPOT)
    await sync_run(client, old["id"])
    retired = await _only_item(client, old["id"])
    assert retired["status"] == "indexed", retired
    data(await client.put(f"/v1/items/{retired['id']}/retired"))

    await html_file(client, new["id"], "depot.html", DEPOT)
    await sync_run(client, new["id"])
    live = await _only_item(client, new["id"])
    body = {"kbIds": [kb["id"]], "question": "when does the Rotterdam depot take pallets"}
    passages = data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]
    found = [p["itemId"] for p in passages if SENTENCE in p["text"]]
    assert found == [live["id"]], (
        f"documents the base answers the sentence from: {found}; the live copy is {live['id']}, "
        f"status {live['status']}, duplicate of {live.get('duplicateOf')}"
    )
