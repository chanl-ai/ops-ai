"""A base's page says what that base's search does: a document one base answers from can be left out of another."""

from __future__ import annotations

import httpx

from .test_bases_and_sources import data
from .test_cleaning import PAGE, html_file, source_in


async def test_a_base_page_judges_a_copy_by_that_base(client: httpx.AsyncClient) -> None:
    owner = "james@harborpine.example"
    claims, quotes = [
        data(await client.post("/v1/knowledge-bases", json={"name": n, "owner": owner}), 201)["id"]
        for n in ("Claims", "Quotes")
    ]
    shared = await source_in(client, [claims, quotes], "Help centre")
    later = await source_in(client, [claims], "Policy pages")
    for source, name in ((shared, "late.html"), (later, "late-notice.html")):
        await html_file(client, source["id"], name, PAGE)
        data(await client.post(f"/v1/sources/{source['id']}/sync"))

    [in_claims] = [
        d
        for d in data(await client.get(f"/v1/knowledge-bases/{claims}/documents"))["data"]
        if d["sourceId"] == shared["id"]
    ]
    [in_quotes] = data(await client.get(f"/v1/knowledge-bases/{quotes}/documents"))["data"]

    assert in_claims["duplicateOf"] and in_claims["warning"].startswith("Left out of search:"), in_claims
    assert "duplicateOf" not in in_quotes and "Left out" not in in_quotes.get("warning", ""), in_quotes
