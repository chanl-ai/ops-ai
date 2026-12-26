"""What a knowledge base answers from, by failure mode: a retired document keeping a live copy of its text out of
search, when the copy arrives after it, when the retired document is rebuilt, and when the document that was kept
is retired while its copy is left out or was never indexed; a retired document skipped for its live copy and still
skipped once restored; and a copy skipped in a base that does not read the document it repeats."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.files import KnowledgeFiles
from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import kb_items
from ops_store import isolation
from ops_store.team_scope import acting_as

from .conftest import kb_client, sync_run
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_cleaning import html_file, source_in
from .test_rebuild import finished

OWNER = "james@harborpine.example"
SENTENCE = "The Rotterdam depot takes pallets from six in the morning until ten at night."
DEPOT = f"""<html><head><title>Depot opening</title></head><body>
<main><h1>Depot opening</h1><p>{SENTENCE}</p></main>
</body></html>""".encode()


async def _only_item(client: httpx.AsyncClient, source_id: str) -> dict[str, str]:
    [item] = data(await client.get(f"/v1/sources/{source_id}/items"))["data"]
    return item


async def test_a_retired_copy_does_not_hide_the_live_copy(client: httpx.AsyncClient, searches: bool) -> None:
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
    assert (live["status"], live.get("duplicateOf")) == ("indexed", None), live
    if searches:
        passages = data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]
        found = [p["itemId"] for p in passages if SENTENCE in p["text"]]
        assert found == [live["id"]], f"documents the base answers the sentence from: {found}; the live copy is {live}"


async def _answering(client: httpx.AsyncClient, kb_id: str) -> list[str]:
    """The documents the base answers the depot sentence from."""
    body = {"kbIds": [kb_id], "question": "when does the Rotterdam depot take pallets"}
    passages = data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]
    return [p["itemId"] for p in passages if SENTENCE in p["text"]]


async def _two_sources(client: httpx.AsyncClient, **second: object) -> tuple[str, str, str]:
    """A base reading two sources with the depot page in the first, indexed. The base, then the two sources."""
    kb = data(await client.post("/v1/knowledge-bases", json={"name": "Logistics", "owner": OWNER}), 201)
    old = await source_in(client, [kb["id"]], "Depot pages")
    new = await source_in(client, [kb["id"]], "Carrier handbook", **second)
    await html_file(client, old["id"], "depot.html", DEPOT)
    await sync_run(client, old["id"])
    return kb["id"], old["id"], new["id"]


async def test_a_retired_document_built_again_does_not_push_the_live_copy_out(
    client: httpx.AsyncClient, searches: bool
) -> None:
    """The first source's page is retired and the same page is indexed in the second. A settings change then builds
    the retired document again: it is not the copy kept, so the base still answers from the second source."""
    kb_id, old, new = await _two_sources(client)
    retired = await _only_item(client, old)
    data(await client.put(f"/v1/items/{retired['id']}/retired"))
    await html_file(client, new, "depot.html", DEPOT)
    await sync_run(client, new)
    live = await _only_item(client, new)
    if searches:
        assert await _answering(client, kb_id) == [live["id"]]

    saved = data(await client.patch(f"/v1/sources/{old}", json={"cleaning": {"furniture": False}}))
    await finished(client, saved["rebuild"]["id"])
    live = await _only_item(client, new)
    assert live.get("duplicateOf") is None, f"the live copy is a duplicate of {live.get('duplicateOf')}"
    if searches:
        assert await _answering(client, kb_id) == [live["id"]]


async def test_retiring_the_copy_that_was_kept_lets_the_one_left_out_answer(
    client: httpx.AsyncClient, searches: bool
) -> None:
    """The same page in both sources: the newer is kept and the older left out of search. Retiring the newer one
    frees the older, which has its own pieces and answers at once."""
    kb_id, old, new = await _two_sources(client)
    await html_file(client, new, "depot.html", DEPOT)
    await sync_run(client, new)
    kept, left_out = await _only_item(client, new), await _only_item(client, old)
    assert left_out.get("duplicateOf") == kept["id"], left_out
    if searches:
        assert await _answering(client, kb_id) == [kept["id"]]

    data(await client.put(f"/v1/items/{kept['id']}/retired"))
    freed = await _only_item(client, old)
    assert freed.get("duplicateOf") is None and "Left out" not in (freed.get("warning") or ""), freed
    if searches:
        assert await _answering(client, kb_id) == [freed["id"]]


async def test_retiring_the_copy_that_was_kept_reads_a_skipped_copy_again(
    client: httpx.AsyncClient, searches: bool
) -> None:
    """The second source leaves out a page whose text the base already holds, so its copy has no pieces. Retiring
    the first source's page has the skipped copy read again, and the base answers from it."""
    kb_id, old, new = await _two_sources(client, cleaning={"duplicates": "skip"})
    await html_file(client, new, "depot.html", DEPOT)
    await sync_run(client, new)
    kept, skipped = await _only_item(client, old), await _only_item(client, new)
    assert skipped["status"] == "skipped", skipped
    if searches:
        assert await _answering(client, kb_id) == [kept["id"]]

    data(await client.put(f"/v1/items/{kept['id']}/retired"))
    again = await _indexed_again(client, new)
    assert again["status"] == "indexed", f"the skipped copy is {again['status']}: {again.get('warning')}"
    if searches:
        assert await _answering(client, kb_id) == [skipped["id"]]


async def _indexed_again(client: httpx.AsyncClient, source_id: str) -> dict[str, str]:
    """The source's one document once it is indexed, or as it stands when that takes too long."""
    item = await _only_item(client, source_id)
    for _ in range(300):
        if item["status"] == "indexed":
            break
        await asyncio.sleep(0.02)
        item = await _only_item(client, source_id)
    return item


async def test_marking_the_kept_copy_outdated_reads_a_skipped_copy_again(client: httpx.AsyncClient) -> None:
    """A base leaves outdated documents out of search, so once the copy that was kept is marked outdated the one
    skipped for it is the only one left to hold the text."""
    _, old, new = await _two_sources(client, cleaning={"duplicates": "skip"})
    await html_file(client, new, "depot.html", DEPOT)
    await sync_run(client, new)
    kept, skipped = await _only_item(client, old), await _only_item(client, new)
    assert skipped["status"] == "skipped", skipped

    data(await client.put(f"/v1/items/{kept['id']}/outdated", json={"note": "Superseded."}))
    again = await _indexed_again(client, new)
    assert again["status"] == "indexed", again


async def test_a_copy_of_an_outdated_document_is_not_left_out(client: httpx.AsyncClient) -> None:
    _, old, new = await _two_sources(client, cleaning={"duplicates": "skip"})
    kept = await _only_item(client, old)
    data(await client.put(f"/v1/items/{kept['id']}/outdated", json={"note": "Superseded."}))
    await html_file(client, new, "depot.html", DEPOT)
    await sync_run(client, new)
    arrived = await _only_item(client, new)
    assert arrived["status"] == "indexed", arrived


async def test_retiring_the_kept_copy_frees_a_skipped_copy_whose_newer_file_is_unread(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """A skipped copy that changed and waits for a reading still holds the text it was skipped for. Once the copy
    kept is retired, that text is what the base answers from until the newer file is read."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        kb_id, old, new = await _two_sources(client, cleaning={"duplicates": "skip"})
        await html_file(client, new, "depot.html", DEPOT)
        await sync_run(client, new)
        kept, skipped = await _only_item(client, old), await _only_item(client, new)
        assert skipped["status"] == "skipped", skipped
        await html_file(client, new, skipped["path"], DEPOT.replace(b"ten at night", b"nine at night"))
        readings.down = True
        await sync_run(client, new)
        assert (await _only_item(client, new))["status"] == "processing"

        data(await client.put(f"/v1/items/{kept['id']}/retired"))
        with acting_as(DEV_TEAM):
            [waiting] = await KnowledgeStore(engine).items(tenant, item_id=skipped["id"])
        if engine.dialect.name == "postgresql":  # SQL Server has no search lane to ask
            assert await _answering(client, kb_id) == [skipped["id"]]
    assert waiting.answers, (waiting.status, waiting.duplicate_of, waiting.chunk_count)


async def test_a_retire_that_fails_while_freeing_copies_retires_nothing(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, searches: bool
) -> None:
    """The retired mark and the freeing of the copies left out are one change: when the second fails, the document
    is not retired and still answers, so no text is left with nothing answering for it."""
    kb_id, _, new = await _two_sources(client)
    await html_file(client, new, "depot.html", DEPOT)
    await sync_run(client, new)
    kept = await _only_item(client, new)

    async def fails(self: KnowledgeStore, tenant: str, item_id: str, digest: str | None) -> list[object]:
        del self, tenant, item_id, digest
        raise RuntimeError("the database went away")

    with monkeypatch.context() as broken, contextlib.suppress(RuntimeError):
        broken.setattr(KnowledgeStore, "copies_of", fails)
        refused = await client.put(f"/v1/items/{kept['id']}/retired")
        assert refused.status_code >= 500, refused.text
    after = await _only_item(client, new)
    assert after["status"] == "indexed" and not after.get("retiredAt"), after
    if searches:
        assert await _answering(client, kb_id) == [kept["id"]]


HANDBOOK = b"""<html><head><title>Carrier handbook</title></head><body>
<main><h1>Carrier handbook</h1><p>Drivers show their booking number at the gate before they unload.</p></main>
</body></html>"""


async def test_an_attachment_retired_with_its_document_frees_the_copy_left_out_for_it(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient, searches: bool
) -> None:
    """The depot page is an attachment of the handbook and the copy kept; another source's copy is left out for it.
    Retiring the handbook retires the attachment with it, and the other source's copy answers again."""
    kb = data(await client.post("/v1/knowledge-bases", json={"name": "Logistics", "owner": OWNER}), 201)
    first = await source_in(client, [kb["id"]], "Depot pages")
    second = await source_in(client, [kb["id"]], "Carrier handbook")
    await html_file(client, first["id"], "depot.html", DEPOT)
    await sync_run(client, first["id"])
    await html_file(client, second["id"], "handbook.html", HANDBOOK)
    await html_file(client, second["id"], "depot.html", DEPOT)
    await sync_run(client, second["id"])
    by_title = {i["title"]: i for i in data(await client.get(f"/v1/sources/{second['id']}/items"))["data"]}
    handbook, attached = by_title["Carrier handbook"], by_title["Depot opening"]
    left_out = await _only_item(client, first["id"])
    assert left_out.get("duplicateOf") == attached["id"], left_out
    with isolation.tenant_wide("test: make an attachment", tenant_id=tenant):
        async with engine.begin() as c:
            mine = (kb_items.c.tenant_id == tenant, kb_items.c.id == attached["id"])
            await c.execute(sa.update(kb_items).where(*mine).values(parent_id=handbook["id"]))

    data(await client.put(f"/v1/items/{handbook['id']}/retired"))
    freed = await _only_item(client, first["id"])
    assert freed.get("duplicateOf") is None, freed
    if searches:
        assert await _answering(client, kb["id"]) == [freed["id"]]


async def test_an_attachment_retired_with_its_document_has_the_copy_skipped_for_it_read(
    engine: AsyncEngine, tenant: str, client: httpx.AsyncClient
) -> None:
    """The depot page is an attachment of the handbook. A source that skips copies never indexed its own depot page;
    retiring the handbook retires the attachment with it, and the skipped page is read and indexed."""
    kb = data(await client.post("/v1/knowledge-bases", json={"name": "Logistics", "owner": OWNER}), 201)
    kept = await source_in(client, [kb["id"]], "Carrier handbook")
    skips = await source_in(client, [kb["id"]], "Depot pages", cleaning={"duplicates": "skip"})
    await html_file(client, kept["id"], "handbook.html", HANDBOOK)
    await html_file(client, kept["id"], "depot.html", DEPOT)
    await sync_run(client, kept["id"])
    by_title = {i["title"]: i for i in data(await client.get(f"/v1/sources/{kept['id']}/items"))["data"]}
    await html_file(client, skips["id"], "depot.html", DEPOT)
    await sync_run(client, skips["id"])
    assert (await _only_item(client, skips["id"]))["status"] == "skipped"
    with isolation.tenant_wide("test: make an attachment", tenant_id=tenant):
        async with isolation.isolated_tx(engine) as c:
            mine = (kb_items.c.tenant_id == tenant, kb_items.c.id == by_title["Depot opening"]["id"])
            await c.execute(sa.update(kb_items).where(*mine).values(parent_id=by_title["Carrier handbook"]["id"]))

    data(await client.put(f"/v1/items/{by_title['Carrier handbook']['id']}/retired"))
    again = await _indexed_again(client, skips["id"])
    assert again["status"] == "indexed", f"the skipped copy is {again['status']}: {again.get('warning')}"


async def test_a_retired_document_built_again_answers_once_restored_after_its_copy_is_deleted(
    client: httpx.AsyncClient, searches: bool
) -> None:
    """The first source skips copies. Its page is retired, the same page is indexed in the second source, and a
    settings change builds the retired page again: it is not skipped for the other, so when that one is deleted and
    this one restored, the base answers from it."""
    kb = data(await client.post("/v1/knowledge-bases", json={"name": "Logistics", "owner": OWNER}), 201)
    first = await source_in(client, [kb["id"]], "Depot pages", cleaning={"duplicates": "skip"})
    second = await source_in(client, [kb["id"]], "Carrier handbook")
    await html_file(client, first["id"], "depot.html", DEPOT)
    await sync_run(client, first["id"])
    retired = await _only_item(client, first["id"])
    data(await client.put(f"/v1/items/{retired['id']}/retired"))
    await html_file(client, second["id"], "depot.html", DEPOT)
    await sync_run(client, second["id"])

    cleaning = {"duplicates": "skip", "furniture": False}
    saved = data(await client.patch(f"/v1/sources/{first['id']}", json={"cleaning": cleaning}))
    await finished(client, saved["rebuild"]["id"])
    copy = await _only_item(client, second["id"])
    assert (await client.delete(f"/v1/items/{copy['id']}")).status_code == 204
    data(await client.delete(f"/v1/items/{retired['id']}/retired"))
    restored = await _only_item(client, first["id"])
    assert restored["status"] == "indexed", restored
    if searches:
        assert await _answering(client, kb["id"]) == [retired["id"]]


async def test_a_copy_is_not_skipped_while_a_base_reads_it_and_not_the_document_it_repeats(
    client: httpx.AsyncClient, searches: bool
) -> None:
    """Two bases read the second source, which skips copies; only one of them reads the first source, which holds the
    same page. Skipping the copy would leave the other base with nothing, so it is indexed and that base answers."""
    both, alone = [
        data(await client.post("/v1/knowledge-bases", json={"name": name, "owner": OWNER}), 201)["id"]
        for name in ("Logistics", "Drivers")
    ]
    first = await source_in(client, [both], "Depot pages")
    second = await source_in(client, [both, alone], "Carrier handbook", cleaning={"duplicates": "skip"})
    for source_id in (first["id"], second["id"]):
        await html_file(client, source_id, "depot.html", DEPOT)
        await sync_run(client, source_id)
    copy = await _only_item(client, second["id"])
    assert copy["status"] == "indexed", copy
    if searches:
        assert await _answering(client, alone) == [copy["id"]]
