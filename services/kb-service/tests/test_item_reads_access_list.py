"""A source's access list and the routes that open one document, on both databases, by failure mode: a person the list
leaves out reading the document's detail, pieces, text or card (200, where a missing item answers 404); a source still
in workspace mode hiding a document from them; and the person the list names losing it. Search filters the same lists
on PostgreSQL only (test_search_reads_access_list.py); these routes read the list as data, so they run on SQL Server
too."""

from __future__ import annotations

from pathlib import Path

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.files import KnowledgeFiles
from ops_kb.store import KnowledgeStore
from ops_store import isolation

from .conftest import kb_client
from .pdfs import RATES
from .test_bases_and_sources import data
from .test_sync import file_source, upload

ANA, BEN = "ana@harborpine.example", "ben@harborpine.example"
ROUTES = ("", "/chunks", "/text", "/card")


async def opened(client: httpx.AsyncClient, item_id: str) -> list[int]:
    return [(await client.get(f"/v1/items/{item_id}{route}")).status_code for route in ROUTES]


async def test_the_item_routes_answer_not_found_to_a_person_the_list_leaves_out_in_source_mode_only(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """fails-when: any of the four item routes answers 200 to a person the list leaves out in source mode, answers
    them 404 in workspace mode, or answers the person the list names anything but 200."""
    intake = KnowledgeFiles(tmp_path)
    async with (
        kb_client(engine, tenant, files=intake) as james,
        kb_client(engine, tenant, email=ANA, files=intake) as ana,
        kb_client(engine, tenant, email=BEN, files=intake) as ben,
    ):
        src = await file_source(james)
        await upload(james, src["id"], "rates.pdf", RATES)
        run = data(await james.post(f"/v1/sources/{src['id']}/sync"))
        [item] = data(await james.get(f"/v1/sources/{src['id']}/items"))["data"]
        assert run["counts"]["upserted"] == 1, run
        with isolation.scope(tenant, DEV_TEAM):
            await KnowledgeStore(engine).set_allowed(tenant, item["id"], 1, [ANA])

        in_workspace = await opened(ana, item["id"]), await opened(ben, item["id"])
        changed = data(await james.patch(f"/v1/sources/{src['id']}", json={"permissions": {"mode": "source"}}))
        in_source = await opened(ana, item["id"]), await opened(ben, item["id"])

    assert changed["permissions"]["mode"] == "source", changed
    assert in_workspace == ([200] * 4, [200] * 4), in_workspace
    assert in_source == ([200] * 4, [404] * 4), in_source
