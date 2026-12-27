"""A passage of a text PDF is cited at the page its text starts on, by failure mode: a PDF whose only heading is on
page 1 labelled every passage p.1, so a citation of page 6 text opened page 1; and a document indexed before that
keeps its wrong page after a full re-sync. The PDF is read by the one reader in this process
(readings_fake.LocalReadings), as documents-service reads it."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Flowable, PageBreak, Paragraph, SimpleDocTemplate
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles
from ops_kb.store.knowledge import kb_chunks

from .conftest import kb_client
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_readings import base_with
from .test_retrieval import ask

ONLY_ON_PAGE_6 = "Safe deposit boxes are inspected by two officers every quarter."
QUESTION = "How often are safe deposit boxes inspected and by whom?"


def filler(page: int) -> str:
    # Over one passage of text a page (the default size is 400 tokens), so page 6's last passage holds only page 6.
    return " ".join(f"Clause {page}.{i} covers routine branch filing rule {page * 100 + i}." for i in range(60))


def six_page_pdf() -> bytes:
    """One heading on page 1, then body text on six pages with no heading between, as a policy is often printed."""
    styles = getSampleStyleSheet()
    story: list[Flowable] = [Paragraph("Branch operations manual", styles["Heading1"])]
    for page in range(1, 7):
        if page > 1:
            story.append(PageBreak())
        body = filler(page) + (f" {ONLY_ON_PAGE_6}" if page == 6 else "")
        story.append(Paragraph(body, styles["BodyText"]))
    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=A4, title="Branch operations manual").build(story)
    return out.getvalue()


def cited(answer: dict[str, Any]) -> dict[str, Any]:
    """The top citation, checked to be a passage that starts on page 6: the snippet is a window of the passage, so
    the page-6 sentence near its end may be cut off, but its first words name their page."""
    assert answer["citations"], answer
    top = answer["citations"][0]
    assert top["snippet"].startswith("Clause 6."), top["snippet"][:120]
    return top


async def test_a_passage_from_page_6_is_cited_at_page_6(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    intake = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        src, kb = await base_with(client, ("manual.pdf", six_page_pdf()))
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        answer = await ask(client, kb["id"], QUESTION)
        citation = cited(answer)
        page_6 = data(await client.get(f"/v1/items/{citation['documentId']}/text", params={"page": 6}))
    assert citation["page"] == 6, answer["citations"]
    assert page_6["page"] == 6 and ONLY_ON_PAGE_6 in str(page_6["sections"]), "the citation opens on its own page"


async def test_a_full_resync_corrects_the_page_of_an_existing_passage(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """Passages indexed before keep the page they were given; a full re-sync re-splits the stored reading and
    rewrites it, which is what the release note asks of PDF sources once."""
    intake = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        src, kb = await base_with(client, ("manual.pdf", six_page_pdf()))
        data(await client.post(f"/v1/sources/{src['id']}/sync"))
        item = cited(await ask(client, kb["id"], QUESTION))["documentId"]
        # As an older index labelled it: every passage at its section's page.
        async with engine.begin() as conn:
            await conn.execute(sa.update(kb_chunks).where(kb_chunks.c.item_id == item).values(page=1))
        before = cited(await ask(client, kb["id"], QUESTION))["page"]
        data(await client.post(f"/v1/sources/{src['id']}/sync", json={"full": True}))
        after = cited(await ask(client, kb["id"], QUESTION))["page"]
    assert (before, after) == (1, 6)
