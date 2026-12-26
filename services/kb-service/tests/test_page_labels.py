"""A passage of a text PDF is cited at the page its text starts on, by failure mode: a PDF whose only heading is on
page 1 labelled every passage p.1, so a citation of page 6 text opened page 1; a document indexed before that keeps
its wrong page after a full re-sync; a passage that runs over a page break names only the page it starts on, though
the fact is on the next; and a passage stored without its last page fails or names one. The PDF is read by the one
reader in this process (readings_fake.LocalReadings), as documents-service reads it."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import httpx
import sqlalchemy as sa
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Flowable, PageBreak, Paragraph, SimpleDocTemplate
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity.fastapi import DEV_TEAM
from ops_kb.files import KnowledgeFiles
from ops_kb.store.knowledge import kb_chunks
from ops_store import isolation

from .conftest import kb_client, sync_run
from .pdfs import policy_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_readings import base_with
from .test_retrieval import ask
from .test_sync import upload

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
        await sync_run(client, src["id"])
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
        await sync_run(client, src["id"])
        item = cited(await ask(client, kb["id"], QUESTION))["documentId"]
        # As an older index labelled it: every passage at its section's page.
        async with engine.begin() as conn:
            await conn.execute(sa.update(kb_chunks).where(kb_chunks.c.item_id == item).values(page=1))
        before = cited(await ask(client, kb["id"], QUESTION))["page"]
        await sync_run(client, src["id"], json={"full": True})
        after = cited(await ask(client, kb["id"], QUESTION))["page"]
    assert (before, after) == (1, 6)


ON_PAGE_2 = "A vault key is replaced within nine days of its loss."
KEY_QUESTION = "How soon is a lost vault key replaced?"


async def two_page_passage(client: httpx.AsyncClient) -> tuple[str, str]:
    """(base id, item id) of a synced PDF: one section from page 1 over the break to page 2, kept whole as one
    passage by the source's size, then one on page 3. The key's fact is on page 2 alone."""
    body = {"type": "file", "name": "Vault rules", "owner": "james@harborpine.example", "ingest": {"size": 2000}}
    src = data(await client.post("/v1/sources", json=body), 201)
    base = {"name": "Vaults", "owner": "james@harborpine.example", "sourceIds": [src["id"]]}
    kb = data(await client.post("/v1/knowledge-bases", json=base), 201)
    rules = " ".join(f"Clause {i} covers routine branch filing rule {100 + i}." for i in range(105))
    records = "Visitor logs are kept for two years."
    pdf = policy_pdf("Vault manual", [("Keys", f"{rules} {ON_PAGE_2}"), ("Records", records)])
    await upload(client, src["id"], "vault.pdf", pdf)
    await sync_run(client, src["id"])
    [item] = [i["id"] for i in data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]]
    pages = [data(await client.get(f"/v1/items/{item}/text", params={"page": n})) for n in (1, 2, 3)]
    assert [ON_PAGE_2 in str(p["sections"]) for p in pages] == [False, True, False], pages
    return kb["id"], item


async def labels(client: httpx.AsyncClient, kb_id: str, item: str) -> dict[str, Any]:
    """(page, last page or "absent") of the top passage or citation of each route, with the locations beside them,
    and of the document's own two passages."""

    def of(shown: dict[str, Any]) -> tuple[Any, Any]:
        return shown["page"], shown.get("pageEnd", "absent")

    asked = {"kbIds": [kb_id], "question": KEY_QUESTION}
    searched = data(await client.post("/v1/knowledge-bases/search", json=asked))["passages"][0]
    queried = await ask(client, kb_id, KEY_QUESTION)
    answered = data(await client.post("/v1/knowledge-bases/answers", json=asked))
    chunks = data(await client.get(f"/v1/items/{item}"))["detail"]["chunks"]
    assert ON_PAGE_2 in searched["text"], searched
    return {
        "search": of(searched),
        "query": of(queried["citations"][0]),
        "answers": of(answered["citations"][0]),
        "document": [of(c) for c in chunks],
        "locations": [searched["location"], queried["chunks"][0]["location"], *(c["location"] for c in chunks)],
    }


async def test_a_passage_over_a_page_break_names_its_first_and_last_page(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        found = await labels(client, *await two_page_passage(client))
    over = (1, 2)
    assert found == {
        "search": over,
        "query": over,
        "answers": over,
        "document": [over, (3, "absent")],
        "locations": ["pp. 1-2, Keys"] * 3 + ["p. 3, Records"],
    }


async def test_a_passage_stored_without_its_last_page_reads_as_before(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        kb_id, item = await two_page_passage(client)
        no_end = sa.update(kb_chunks).where(kb_chunks.c.item_id == item).values(page_end=None)
        with isolation.scope(tenant, DEV_TEAM):
            async with isolation.isolated_tx(engine) as conn:
                assert (await conn.execute(no_end)).rowcount == 2
        found = await labels(client, kb_id, item)
    first = (1, "absent")
    assert found == {
        "search": first,
        "query": first,
        "answers": first,
        "document": [first, (3, "absent")],
        "locations": ["p. 1, Keys"] * 3 + ["p. 3, Records"],
    }
