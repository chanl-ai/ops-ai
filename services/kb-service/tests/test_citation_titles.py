"""What a citation names an uploaded file by, by failure mode: a PDF whose metadata title is junk ("(anonymous)") cited
by that title instead of its file name; a row on a workbook's second sheet cited under the first sheet's name, since the
first sheet's name became the document's title; and an item indexed before the rule keeping its wrong title after a
rebuild from its stored reading. A typed page keeps its typed title and a plugin item its system's title
(test_pages.py, test_tool_sources.py)."""

from __future__ import annotations

import io
from typing import Any

import httpx
from openpyxl import Workbook
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Flowable, Paragraph, SimpleDocTemplate
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.store import KnowledgeStore
from ops_store import isolation

from .conftest import intakes
from .test_bases_and_sources import data
from .test_rebuild import finished
from .test_retrieval import ask
from .test_sync import file_source

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def anonymous_pdf() -> bytes:
    """A fee schedule whose producer wrote "(anonymous)" as the PDF's metadata title, as many PDF tools do."""
    styles = getSampleStyleSheet()
    out = io.BytesIO()
    story: list[Flowable] = [
        Paragraph("Late payments", styles["Heading1"]),
        Paragraph("A late payment fee of 35 dollars applies after a 15 day grace period.", styles["BodyText"]),
    ]
    SimpleDocTemplate(out, pagesize=A4, title="(anonymous)").build(story)
    return out.getvalue()


def rates_workbook() -> bytes:
    workbook = Workbook()
    auto = workbook.active
    assert auto is not None
    auto.title = "Auto loans"
    auto.append(["Product", "Annual rate"])
    auto.append(["New car loan", "5.9%"])
    homes = workbook.create_sheet("Mortgages")
    homes.append(["Product", "Annual rate"])
    homes.append(["Thirty year fixed mortgage", "6.4%"])
    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()


async def base_of(client: httpx.AsyncClient, *files: tuple[str, bytes, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    src = await file_source(client)
    body = {"name": "Lending", "owner": "maya@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=body), 201)
    for name, content, mime in files:
        stored = await intakes[client].put("t", DEV_TEAM, content, name=name, mime=mime, actor="james")
        data(await client.post(f"/v1/sources/{src['id']}/files", json={"fileIds": [stored.file_id]}))
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    return src, kb


async def test_a_pdf_with_a_junk_metadata_title_is_cited_by_its_file_name(client: httpx.AsyncClient) -> None:
    src, kb = await base_of(client, ("Fee schedule 2026.pdf", anonymous_pdf(), "application/pdf"))
    item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    top = (await ask(client, kb["id"], "What is the late payment fee?"))["citations"][0]
    assert (item["title"], top["title"]) == ("Fee schedule 2026.pdf", "Fee schedule 2026.pdf"), (item, top)


async def test_a_second_sheet_row_is_cited_by_the_file_and_that_sheet_alone(client: httpx.AsyncClient) -> None:
    _, kb = await base_of(client, ("rates.xlsx", rates_workbook(), XLSX))
    answer = await ask(client, kb["id"], "What is the annual rate of a thirty year fixed mortgage?")
    top = next(c for c in answer["citations"] if "Thirty year fixed" in c["snippet"])
    assert (top["title"], top["section"]) == ("rates.xlsx", "Mortgages"), top
    assert all("Auto loans" not in c["title"] for c in answer["citations"]), answer["citations"]


async def test_a_rebuild_retitles_a_file_indexed_under_its_metadata_title(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    src, kb = await base_of(client, ("Fee schedule 2026.pdf", anonymous_pdf(), "application/pdf"))
    item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    with isolation.scope(tenant, DEV_TEAM):
        await KnowledgeStore(engine).update_item(tenant, item["id"], {"title": "(anonymous)"})
    saved = data(await client.patch(f"/v1/sources/{src['id']}", json={"ingest": {"size": 300}}))
    assert (await finished(client, saved["rebuild"]["id"]))["status"] == "success"
    rebuilt = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    top = (await ask(client, kb["id"], "What is the late payment fee?"))["citations"][0]
    assert (rebuilt["title"], top["title"]) == ("Fee schedule 2026.pdf", "Fee schedule 2026.pdf"), (rebuilt, top)


async def test_a_sync_retitles_an_unchanged_file_indexed_under_its_metadata_title(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    src, kb = await base_of(client, ("Fee schedule 2026.pdf", anonymous_pdf(), "application/pdf"))
    item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    with isolation.scope(tenant, DEV_TEAM):
        await KnowledgeStore(engine).update_item(tenant, item["id"], {"title": "(anonymous)"})
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    synced = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    top = (await ask(client, kb["id"], "What is the late payment fee?"))["citations"][0]
    assert (synced["title"], synced["version"], top["title"]) == (
        "Fee schedule 2026.pdf",
        item["version"],
        "Fee schedule 2026.pdf",
    ), (synced, top)


async def test_a_titled_file_keeps_its_title_and_an_untitled_one_cites_its_file_name(client: httpx.AsyncClient) -> None:
    titled = (
        b"# Wire Transfer Policy\n\n## 4.2 Daily limits\n\nThe daily wire limit for a personal account is 25,000.\n"
    )
    untitled = b"Branch hours are 9 to 5 on weekdays and 9 to 1 on Saturdays.\n"
    # A file whose own name reads like a placeholder title is still titled by that name, and is not split again.
    placeholder_named = b"A stop payment costs 20 and stays in force for six months.\n"
    src, kb = await base_of(
        client,
        ("doc_wire_limits.md", titled, "text/markdown"),
        ("branch-hours.txt", untitled, "text/plain"),
        ("Microsoft Word - Fee schedule.txt", placeholder_named, "text/plain"),
    )
    wire = (await ask(client, kb["id"], "What is the daily wire limit?"))["citations"][0]
    hours = (await ask(client, kb["id"], "What are the branch hours on Saturday?"))["citations"][0]
    again = data(await client.post(f"/v1/sources/{src['id']}/sync"))
    assert wire["title"] == "Wire Transfer Policy" and wire["section"].endswith("4.2 Daily limits"), wire
    assert hours["title"] == "branch-hours.txt", hours
    assert again["counts"]["unchanged"] == 3 and again["counts"]["upserted"] == 0, again["counts"]
