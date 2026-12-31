"""Which document a title would write to, by failure mode: a screen spelling the page's stored name itself and
replacing a page it did not find, or not saying that another document already has the title."""

from __future__ import annotations

import httpx

from .conftest import sync_run
from .test_bases_and_sources import data
from .test_cleaning import html_file, source_in

OWNER = "james@harborpine.example"
HOURS = b"""<html><head><title>Opening hours</title></head><body>
<main><h1>Opening hours</h1><p>The branch opens at nine and closes at five on weekdays.</p></main>
</body></html>"""


async def test_a_title_names_the_page_it_would_replace_and_the_documents_that_share_it(
    client: httpx.AsyncClient,
) -> None:
    kb = data(await client.post("/v1/knowledge-bases", json={"name": "Branches", "owner": OWNER}), 201)
    uploads = await source_in(client, [kb["id"]], "Branch pages")
    await html_file(client, uploads["id"], "hours.html", HOURS)
    await sync_run(client, uploads["id"])
    [uploaded] = data(await client.get(f"/v1/sources/{uploads['id']}/items"))["data"]
    lookup = f"/v1/knowledge-bases/{kb['id']}/pages/lookup"

    before = data(await client.get(lookup, params={"title": "Opening hours"}))
    assert before["replaces"] is None, "no page is written under the title yet"
    assert [d["id"] for d in before["sameTitle"]] == [uploaded["id"]], before

    page = data(
        await client.post(f"/v1/knowledge-bases/{kb['id']}/pages", json={"title": "Opening hours", "text": "x y"}), 201
    )
    found = data(await client.get(lookup, params={"title": "Opening hours"}))
    assert found["replaces"]["id"] == page["id"] and [d["id"] for d in found["sameTitle"]] == [uploaded["id"]], found
    # The stored name is made from the title: another spelling of it writes to the same page.
    spelled = data(await client.get(lookup, params={"title": "  opening   HOURS! "}))
    assert spelled["replaces"]["id"] == page["id"], spelled
    other = data(await client.get(lookup, params={"title": "Closing days"}))
    assert other == {"replaces": None, "sameTitle": []}, other

    in_source = data(
        await client.get(f"/v1/sources/{page['sourceId']}/items/lookup", params={"title": "Opening hours"})
    )
    assert in_source["replaces"]["id"] == page["id"] and in_source["sameTitle"] == [], in_source
    unknown = await client.get("/v1/knowledge-bases/kb_nothing/pages/lookup", params={"title": "Opening hours"})
    assert unknown.status_code == 404, unknown.text
