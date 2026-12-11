"""A base whose only document failed, by failure mode: the base header saying "Never indexed" beside a failed document,
the Documents badge counting 0 while the table lists the failed document, and a reading that fails in the background
leaving the base header and counts out of step with the document row that shows the reason, and the source page
judging the base's health without its counts. The reason itself is held by test_sync.py and test_readings.py; these
tests hold that the base says the same thing as the document."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.files import KnowledgeFiles

from .conftest import kb_client
from .pdfs import blank_scan_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_readings import documents, waiting_scan
from .test_sync import file_source, upload


async def base_with_a_failed_scan(client: httpx.AsyncClient) -> str:
    src = await file_source(client)
    body = {"name": "Teller", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    await upload(client, src["id"], "scan.pdf", blank_scan_pdf())
    run = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    assert run["counts"]["failed"] == 1, run
    return str(kb["id"])


async def test_a_base_whose_only_document_failed_does_not_say_never_indexed(client: httpx.AsyncClient) -> None:
    """fails-when: the base header says "Never indexed" (health "never") while its one document is failed."""
    kb = data(await client.get(f"/v1/knowledge-bases/{await base_with_a_failed_scan(client)}"))
    assert kb["health"] != "never" and "Never indexed" not in kb["healthReasons"], kb["healthReasons"]
    assert any("failed" in reason for reason in kb["healthReasons"]), kb["healthReasons"]


async def test_the_documents_badge_counts_what_the_documents_table_lists(client: httpx.AsyncClient) -> None:
    """fails-when: the base's stats.documents is 0 while the documents list holds the failed document."""
    kb_id = await base_with_a_failed_scan(client)
    table = data(await client.get(f"/v1/knowledge-bases/{kb_id}/documents"))
    kb = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))
    assert kb["stats"]["documents"] == table["pagination"]["total"] == 1, (kb["stats"], table["pagination"])


async def test_the_source_page_gives_a_base_with_a_failed_document_the_health_the_base_gives(
    client: httpx.AsyncClient,
) -> None:
    """fails-when: the source page's Used by row judges the base without its counts and says "never" for a base
    whose only document failed, while the base itself says "degraded"."""
    kb = data(await client.get(f"/v1/knowledge-bases/{await base_with_a_failed_scan(client)}"))
    source = data(await client.get(f"/v1/sources/{kb['sources'][0]['sourceId']}"))
    assert kb["health"] == "degraded", kb["health"]
    assert [(r["id"], r["health"]) for r in source["readers"]] == [(kb["id"], "degraded")], source["readers"]


async def test_a_reading_that_fails_later_shows_one_reason_in_the_row_the_header_and_the_counts(
    engine: AsyncEngine, tenant: str, tmp_path: Any
) -> None:
    """fails-when: after documents-service reports the reading failed, the row shows its reason but the base header
    still says "Never indexed" or its counts do not include the failed document."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        _, fid = await waiting_scan(client, readings)
        kb_id = data(await client.get("/v1/knowledge-bases"))["data"][0]["id"]
        event = {
            "name": "reading.failed",
            "key": f"reading.failed:{fid}",
            "teamId": DEV_TEAM,
            "payload": {"fileId": fid},
        }
        settled = await client.post("/v1/events", json=event, headers=documents(tenant))
        table = data(await client.get(f"/v1/knowledge-bases/{kb_id}/documents"))
        kb = data(await client.get(f"/v1/knowledge-bases/{kb_id}"))
    assert settled.json()["data"]["items"] == 1, settled.text
    row = table["data"][0]
    assert row["status"] == "failed" and "no text" in row["error"], row
    assert kb["health"] != "never" and any("failed" in r for r in kb["healthReasons"]), kb["healthReasons"]
    assert kb["stats"]["documents"] == table["pagination"]["total"] == 1, (kb["stats"], table["pagination"])
