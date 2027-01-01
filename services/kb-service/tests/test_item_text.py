"""An item's text beside its original, by failure mode: the text loses its sections, so a person cannot read it
section by section; a paragraph carries no place on the page, so selecting it highlights nothing; a page a model
described is shown as the author's words, or is not citable at its own page; a page left unread says nothing about
why; a file without pages (Markdown, Word) claims places on a page it does not have; and a sheet that holds
only a picture is called a page, or left out without a word."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from openpyxl import Workbook
from openpyxl.drawing.image import Image as SheetImage
from PIL import Image
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_contracts import readings as readings_contract
from ops_identity import Auth
from ops_identity.fastapi import DEV_TEAM
from ops_ingest import ParsedDocument
from ops_ingest.models import Paragraph, SourceMetadata
from ops_ingest.parsers.builder import DocumentBuilder
from ops_ingest.parsers.spreadsheet import XLSX_MIME
from ops_ingest.reading import version_of
from ops_kb.agents import StaticAgents
from ops_kb.app import create_kb_app
from ops_kb.files import KnowledgeFiles
from ops_kb.item_text import item_text
from ops_kb.repeats import line_digest, lines_of, repeated, without
from ops_kb.source_settings import Cleaning
from ops_kb.store.knowledge import kb_items
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import json_list, json_object
from ops_service_kit.settings import Settings

from .conftest import Serving, kb_client, sync_run
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_readings import base_with, read_event
from .test_rebuild import finished
from .test_retrieval import ask
from .test_sync import file_source, upload
from .test_web_source import SITE, WebPlugin, site_source

PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
DIAGRAM = "Three boxes, Mobile app, Intake service and Event queue, joined left to right by arrows."
# The version a PDF is read and kept under, later than READER_VERSION once its reading changed.
PDF_READER = version_of("application/pdf")


def review_pdf() -> bytes:
    """Page 1: a heading and a two-line paragraph. Page 2: nothing in its text layer (a picture). Page 3: blank, left
    unread by the reader."""
    out = io.BytesIO()
    c = Canvas(out, pagesize=LETTER)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(72, 720, "Claims intake review")
    c.setFont("Helvetica", 11)
    c.drawString(72, 680, "The event queue went live in three regions in October and carries")
    c.drawString(72, 666, "every claim photo to the adjusters within five minutes of upload.")
    c.showPage()
    c.showPage()
    c.showPage()
    c.save()
    return out.getvalue()


class _NoWords:
    """OCR that finds no words, so the diagram page is left for the model without Tesseract installed."""

    def image_to_words(self, image: object) -> list[Any]:
        del image
        return []


async def test_item_text_has_sections_line_boxes_and_the_model_page_marked(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake, engine=_NoWords())
    readings.described = {2: DIAGRAM}
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, kb = await base_with(client, ("review.pdf", review_pdf()))
        await sync_run(client, src["id"])
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
        text: dict[str, Any] = data(await client.get(f"/v1/items/{item['id']}/text"))
        second: dict[str, Any] = data(await client.get(f"/v1/items/{item['id']}/text", params={"page": 2}))
        past: dict[str, Any] = data(await client.get(f"/v1/items/{item['id']}/text", params={"page": 99}))
        asked = len(readings.asks)
        answer = await ask(client, kb["id"], "How do the mobile app and the event queue connect?")
        # How each page was read is kept at index time, so a query asks documents-service nothing.
        assert readings.asks[asked:] == [], readings.asks[asked:]
        async with engine.begin() as conn:
            await conn.execute(sa.update(kb_items).where(kb_items.c.id == item["id"]).values(page_readers=None))
        older = await ask(client, kb["id"], "How do the mobile app and the event queue connect?")
    # Short sections are joined, so one chunk runs from the typed page 1 to page 2, which a model described.
    over = [c["readBy"] for c in older["citations"] if c.get("pageEnd", c["page"]) == 2]
    assert over == ["model"], "an item indexed before still says"
    assert text["status"] == "done" and text["paged"] is True, text
    paths = [s["headingPath"] for s in text["sections"]]
    assert paths[0] == ["Claims intake review"], paths
    paragraph = text["sections"][0]["blocks"][0]
    assert paragraph["kind"] == "paragraph" and "five minutes" in paragraph["text"], paragraph
    assert len(paragraph["boxes"]) == 2 and {b["page"] for b in paragraph["boxes"]} == {1}, "one box per line"
    assert text["page"] == 1 and all(b["page"] == 1 for s in text["sections"] for b in s["blocks"]), "one page a time"
    described = [b for s in second["sections"] for b in s["blocks"] if b["readBy"] == "model"]
    assert len(described) == 1 and described[0]["page"] == 2 and described[0]["boxes"][0]["w"] == 1.0, described
    assert second["sections"][0]["headingPath"] == ["Claims intake review"], "headings carry over from earlier pages"
    assert second["sections"][0]["page"] == 2, "a section running on is shown at the page asked for"
    assert past["page"] == 3 and past["sections"] == [], "a page past the last is the last"
    pages = {p["number"]: p for p in text["pages"]}
    assert pages[2]["readBy"] == "model" and pages[3]["unreadReason"], pages
    assert text["notes"] == [f"Page 3 was not read. {pages[3]['unreadReason']}"], text["notes"]
    assert any(c.get("pageEnd", c["page"]) == 2 for c in answer["citations"]), answer["citations"]
    # The citation and the piece list say how the page was read, so a model's description is checked, not trusted.
    assert [c["readBy"] for c in answer["citations"] if c.get("pageEnd", c["page"]) == 2] == ["model"], answer[
        "citations"
    ]
    assert "model" in [c.get("readBy") for c in answer["chunks"]], answer["chunks"]


async def test_text_of_a_file_without_pages_has_sections_and_no_boxes(client: httpx.AsyncClient) -> None:
    body = {"type": "text", "name": "Notes", "collection": "Notes", "owner": "james@harborpine.example"}
    src = data(await client.post("/v1/sources", json=body), 201)
    put = {
        "name": "refunds.md",
        "text": "# Refunds\n\nRefunds post within two days.\n\n# Disputes\n\nA dispute pauses it.",
    }
    item = data(await client.post(f"/v1/sources/{src['id']}/items", json=put))
    text = data(await client.get(f"/v1/items/{item['item']['id']}/text"))
    assert text["status"] == "done" and text["paged"] is False, text
    assert [s["headingPath"] for s in text["sections"]] == [["Refunds"], ["Disputes"]], text["sections"]
    assert all(b["page"] is None and b["boxes"] == [] for s in text["sections"] for b in s["blocks"])


async def test_a_sheet_that_holds_only_a_picture_is_named_with_why_it_was_not_read(client: httpx.AsyncClient) -> None:
    book = Workbook()
    rates = book.active
    assert rates is not None
    rates.append(["Term", "Rate"])
    rates.append(["One year", "3.1"])
    png = io.BytesIO()
    Image.new("RGB", (90, 50), "white").save(png, "PNG")
    book.create_sheet("Flow plan").add_image(SheetImage(png), "B2")
    out = io.BytesIO()
    book.save(out)
    src = await file_source(client)
    await upload(client, src["id"], "rates.xlsx", out.getvalue(), mime=XLSX_MIME)
    await sync_run(client, src["id"])
    item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    text = data(await client.get(f"/v1/items/{item['id']}/text"))
    said = "Flow plan: This sheet holds only a picture."
    assert (item["status"], text["notes"]) == ("indexed", [said]) and item["warning"] == said, (item, text)


@pytest.mark.usefixtures("sections_apart")
async def test_a_page_described_on_a_retry_reaches_search(engine: AsyncEngine, tenant: str, tmp_path: Path) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake, engine=_NoWords())
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, kb = await base_with(client, ("review.pdf", review_pdf()))
        await sync_run(client, src["id"])
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
        # documents-service describes page 2 on a retry and says so again, as its own event for that reading.
        readings.described, readings.kept = {2: DIAGRAM}, {}

        async def finished(key: str) -> int:
            said = {"fileId": item["fileId"], "readerVersion": PDF_READER, "settingsKey": key, "redescribed": True}
            name = readings_contract.FINISHED
            at = readings_contract.event_key(
                name, digest=item["digest"], reader_version=PDF_READER, settings_key=key, file_id=item["fileId"],
                described=1,
            )  # fmt: skip
            event = {"name": name, "key": at, "teamId": DEV_TEAM, "payload": said}
            return await read_event(client, engine, tenant, event)

        mine = f"auto:eng:p-{src['sensitivity']}"
        settled = [await finished(f"auto:fra:p-{src['sensitivity']}"), await finished(mine), await finished(mine)]
        answer = await ask(client, kb["id"], "How do the mobile app and the event queue connect?")
    # Another reading of the file settles nothing; the item's own once; the same event again nothing more.
    assert item["status"] == "indexed" and settled == [0, 1, 0], settled
    assert any(c.get("page") == 2 for c in answer["citations"]), answer


def test_a_failed_reading_is_not_called_still_being_read() -> None:
    got = item_text("it1", "f1", PPTX, {"status": "failed"}, Cleaning())
    assert got["status"] == "none" and got["notes"] == [], got


def test_a_slide_with_only_a_title_shows_its_title() -> None:
    title: Json = {"id": "p1.b0", "kind": "heading", "level": 1, "text": "Claims intake review", "box": [0, 0, 1, 1]}
    body: Json = {"id": "p2.b1", "kind": "paragraph", "text": "Refunds move in March.", "box": [0, 0, 1, 1]}
    answer: Json = {
        "status": "done", "facts": {"paged": True},
        "pages": [
            {"number": 1, "source": "text", "blocks": [title]},
            {"number": 2, "source": "text", "blocks": [{**title, "id": "p2.b0", "text": "Next steps"}, body]},
        ],
    }  # fmt: skip

    def shown(page: int) -> list[str]:
        got = item_text("it1", "f1", PPTX, answer, Cleaning(), page=page)
        blocks = (json_object(b) for s in json_list(got["sections"]) for b in json_list(json_object(s)["blocks"]))
        return [str(b["text"]) for b in blocks]

    assert shown(1) == ["Claims intake review"]
    assert shown(2) == ["Refunds move in March."]


def test_a_sheet_table_reads_a_row_to_a_line_so_a_target_matches_its_measure() -> None:
    cells: list[Json] = [
        {"id": f"p1.b0.r{r}.c{c}", "row": r, "col": c, "text": t}
        for r, row in enumerate([["Measure", "Target", "Owner"], ["Reads on time", "99.5 percent", "Tomas Varga"]])
        for c, t in enumerate(row)
    ]
    table: Json = {
        "id": "p1.b0", "kind": "table", "text": "Measure\nTarget\nOwner\nReads on time\n99.5 percent\nTomas Varga",
        "cells": list[JsonValue](cells), "box": [0, 0, 1, 1],
    }  # fmt: skip
    answer: Json = {
        "status": "done",
        "facts": {"paged": False},
        "pages": [{"number": 1, "source": "text", "blocks": [table]}],
    }
    got = item_text(
        "it1", "f1", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", answer, Cleaning(), page=1
    )
    block = json_object(json_list(json_object(json_list(got["sections"])[0])["blocks"])[0])
    assert block["text"] == "Measure | Target | Owner\nReads on time | 99.5 percent | Tomas Varga", block["text"]


def test_a_reading_that_counts_no_pages_and_says_nothing_of_paging_is_not_paged() -> None:
    """Read as paged, a file without pages gets page numbers, and all but one "page" of its text is hidden."""

    def block(number: int, text: str) -> Json:
        return {"id": f"p{number}.b0", "kind": "paragraph", "text": text, "box": [0, 0, 1, 1]}

    answer: Json = {
        "status": "done",
        "facts": {},
        "pages": [
            {"number": 1, "source": "text", "blocks": [block(1, "Wires are held.")]},
            {"number": 2, "source": "text", "blocks": [block(2, "Holds clear at five.")]},
        ],
    }
    got = item_text("it1", "f1", "text/plain", answer, Cleaning())
    shown = [json_object(b)["text"] for s in json_list(got["sections"]) for b in json_list(json_object(s)["blocks"])]
    assert got["paged"] is False and shown == ["Wires are held.", "Holds clear at five."], got


def _para(id_: str, text: str, top: float) -> Json:
    """A one-line paragraph with its line box, as the PDF reader writes it."""
    box: list[JsonValue] = [72.0, top, 400.0, top + 12.0]
    return {"id": id_, "kind": "paragraph", "text": text, "box": box, "lines": [{"text": text, "box": box}]}


def _blocks(got: Json) -> list[Json]:
    return [json_object(b) for s in json_list(got["sections"]) for b in json_list(json_object(s)["blocks"])]


def test_a_reading_that_does_not_say_it_is_paged_is_paged_only_when_it_has_pages() -> None:
    heading: Json = {"id": "p1.b0", "kind": "heading", "level": 1, "text": "Refunds"}
    body: Json = {"id": "p1.b1", "kind": "paragraph", "text": "Refunds post within two days."}
    pages: list[JsonValue] = [{"number": 1, "source": "text", "blocks": [heading, body]}]
    unsaid = item_text("it1", "f1", "text/markdown", {"status": "done", "facts": {}, "pages": pages}, Cleaning())
    assert unsaid["paged"] is False and unsaid["page"] is None, unsaid
    assert [b["text"] for b in _blocks(unsaid)] == ["Refunds post within two days."], unsaid["sections"]
    two: list[JsonValue] = [
        {"number": 1, "source": "text", "blocks": [_para("p1.b0", "Page one.", 100.0)]},
        {"number": 2, "source": "text", "blocks": [_para("p2.b0", "Page two.", 100.0)]},
    ]
    counted = item_text("it1", "f1", "application/pdf", {"status": "done", "facts": {"pageCount": 2}, "pages": two},
                        Cleaning(), page=1)  # fmt: skip
    assert counted["paged"] is True and [b["text"] for b in _blocks(counted)] == ["Page one."], counted


def test_a_paragraph_over_a_page_break_is_one_block_shown_on_both_pages() -> None:
    title: Json = {"id": "p1.b0", "kind": "heading", "level": 1, "text": "Claims intake review"}
    start = _para("p1.b1", "The queue carries every claim photo to the", 700.0)
    answer: Json = {
        "status": "done", "facts": {"paged": True, "pageCount": 2},
        "pages": [
            {"number": 1, "source": "text", "blocks": [title, start]},
            {"number": 2, "source": "text", "blocks": [_para("p2.b0", "adjusters within five minutes.", 72.0)]},
        ],
    }  # fmt: skip
    first, second = (_blocks(item_text("it1", "f1", "application/pdf", answer, Cleaning(), page=n)) for n in (1, 2))
    whole = "The queue carries every claim photo to the adjusters within five minutes."
    assert [b["text"] for b in first] == [whole] and [b["text"] for b in second] == [whole], (first, second)
    assert first[0]["id"] == second[0]["id"] == "p1.b1", "selecting either half selects the same paragraph"
    assert sorted({str(json_object(b)["page"]) for b in json_list(first[0]["boxes"])}) == ["1", "2"], first[0]["boxes"]


def test_a_heading_or_a_finished_sentence_at_a_page_break_starts_anew() -> None:
    def blocks_of(next_first: Json, last: str) -> list[Json]:
        march = _para("p2.b1", "Refunds move in March.", 100.0)
        answer: Json = {
            "status": "done", "facts": {"paged": True, "pageCount": 2},
            "pages": [
                {"number": 1, "source": "text", "blocks": [_para("p1.b0", last, 700.0)]},
                {"number": 2, "source": "text", "blocks": [next_first, march]},
            ],
        }  # fmt: skip
        return _blocks(item_text("it1", "f1", "application/pdf", answer, Cleaning(), page=2))

    heading: Json = {"id": "p2.b0", "kind": "heading", "level": 1, "text": "Next steps", "box": [72, 72, 300, 90]}
    after_heading = blocks_of(heading, "The queue carries every claim photo to the")
    assert [b["text"] for b in after_heading] == ["Refunds move in March."], after_heading
    finished = blocks_of(_para("p2.b0", "Adjusters reply the same day.", 72.0), "The queue went live in October.")
    assert [b["text"] for b in finished] == ["Adjusters reply the same day.", "Refunds move in March."], finished


@pytest.mark.parametrize(
    "last", ["Claims line 1-800-555-0100", "Forms at https://example.com/claims", "Policy number PX-20431"]
)
def test_a_page_ending_in_a_number_link_or_label_does_not_run_into_the_next_page(last: str) -> None:
    """A line with no closing mark is often whole (a phone number, a link, a label), and the next page starting a new
    sentence shows it: joining them glued two unrelated paragraphs into one block."""
    answer: Json = {
        "status": "done", "facts": {"paged": True, "pageCount": 2},
        "pages": [
            {"number": 1, "source": "text", "blocks": [_para("p1.b0", last, 700.0)]},
            {"number": 2, "source": "text", "blocks": [_para("p2.b0", "Adjusters reply the same day.", 72.0)]},
        ],
    }  # fmt: skip
    got = _blocks(item_text("it1", "f1", "application/pdf", answer, Cleaning(), page=2))
    assert [b["text"] for b in got] == ["Adjusters reply the same day."], got


def test_a_page_footer_kept_by_the_cleaning_is_not_the_text_a_next_page_runs_on_from() -> None:
    """With furniture kept, a footer is the last block of its page and ends with no closing mark, so a next page that
    starts in lower case was glued onto it ("Page 1 of 2 adjusters within five minutes"). The footer stays its own
    block whether the sentence is joined across it or left apart."""
    start = _para("p1.b0", "The queue carries every claim photo to the", 700.0)
    footer: Json = {**_para("p1.b1", "Page 1 of 2", 760.0), "furniture": True}
    answer: Json = {
        "status": "done", "facts": {"paged": True, "pageCount": 2},
        "pages": [
            {"number": 1, "source": "text", "blocks": [start, footer]},
            {"number": 2, "source": "text", "blocks": [_para("p2.b0", "adjusters within five minutes.", 72.0)]},
        ],
    }  # fmt: skip
    shown = item_text("it1", "f1", "application/pdf", answer, Cleaning(), every_page=True)
    texts = [str(b["text"]) for b in _blocks(shown)]
    assert "Page 1 of 2" in texts, texts
    assert any("adjusters within five minutes." in t for t in texts), texts


# Three pages with a "Page n of 3" footer; page 1 ends mid-sentence and page 2 carries it on. The console use case
# uc-994 pushes the same file.
FOOTED = Path(__file__).parent / "fixtures" / "page-footers.pdf"


@pytest.mark.parametrize("cleaned", [False, True], ids=["footer kept", "footer cleaned"])
async def test_a_pdf_s_page_number_footer_never_merges_into_another_block(
    engine: AsyncEngine, tenant: str, tmp_path: Path, cleaned: bool
) -> None:
    """The footer was indexed inside the words around it ("photo to the Page 1 of 3 adjusters"). With furniture
    cleaning on it is dropped; kept, it is a block of its own on its own page."""
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src, _ = await base_with(client, ("footer.pdf", FOOTED.read_bytes()))
        data(await client.patch(f"/v1/sources/{src['id']}", json={"cleaning": {"furniture": cleaned}}))
        await sync_run(client, src["id"])
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
        stored = data(await client.get(f"/v1/items/{item['id']}"))["detail"]
        shown = [data(await client.get(f"/v1/items/{item['id']}/text", params={"page": page})) for page in (1, 2, 3)]
    texts = [[str(b["text"]) for b in _blocks(got)] for got in shown]
    blocks = [*(str(c["text"]) for c in stored["chunks"]), *(t for page in texts for t in page)]
    assert any("five minutes" in t for t in blocks), blocks
    number = re.compile(r"Page \d of 3")
    merged = [t for t in blocks if number.search(t) and number.sub("", t).strip()]
    assert not merged, merged
    if cleaned:
        assert not [t for t in blocks if number.search(t)], blocks
    else:
        assert all(f"Page {n} of 3" in texts[n - 1] for n in (1, 2, 3)), texts


REGULATED = "Harbour Insurance is authorised and regulated by the Financial Conduct Authority."
NEWSLETTER = "Subscribe to our newsletter"
LATE_CLAIM = "You can still claim after the 30 day window if the delay did not harm our assessment."


def _site_page(title: str, *paragraphs: str) -> str:
    """A page whose every line is a plain paragraph of its main element, so no tag marks any of it as furniture."""
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return f"<html><head><title>{title}</title></head><body><main><h1>{title}</h1>{body}</main></body></html>"


async def test_a_site_line_and_a_newsletter_line_cleaning_dropped_are_counted_and_left_out_of_the_text(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    """Search leaves out a line the site repeats on every page and a newsletter line; a document view that still shows
    both and counts nothing removed tells a person the cleaning did nothing."""
    web = WebPlugin()
    web.pages = {
        f"{SITE}/claims/step-{n}": _site_page(f"Step {n}", f"Adjuster {n} checks step {n} of a claim.", REGULATED)
        for n in range(3)
    }
    late = f"{SITE}/claims/late"
    web.pages[late] = _site_page("Telling us late", LATE_CLAIM, REGULATED, NEWSLETTER)
    auth = Auth.for_dev(Settings(), audience="kb", name="james", email="james@harborpine.example", tenant_id=tenant)
    files = KnowledgeFiles(tmp_path)
    app = create_kb_app(engine, auth=auth, files=files, agents=StaticAgents(), tools=web,  # type: ignore[arg-type]
                        readings=LocalReadings(files))  # fmt: skip
    async with Serving(app, base_url="http://kb") as kb:
        src, _ = await site_source(kb)
        data(await kb.post(f"/v1/sources/{src['id']}/sync"))
        runs = data(await kb.get(f"/v1/sources/{src['id']}/runs"))["data"]
        await finished(kb, next(r for r in runs if r["trigger"] == "settings")["id"])
        items = data(await kb.get(f"/v1/sources/{src['id']}/items"))["data"]
        item = next(i for i in items if i["url"] == late)
        detail = data(await kb.get(f"/v1/items/{item['id']}"))
        text = data(await kb.get(f"/v1/items/{item['id']}/text"))
    indexed = " ".join(c["text"] for c in detail["detail"]["chunks"])
    assert LATE_CLAIM in indexed and REGULATED not in indexed and NEWSLETTER not in indexed, indexed
    removed = sum(p["removedChars"] for p in detail["reading"]["pages"])
    assert removed > 0, f"cleaning dropped two lines of this page and the document says it removed {removed} characters"
    shown = [b["text"] for s in text["sections"] for b in s["blocks"]]
    assert LATE_CLAIM in shown and REGULATED not in shown and NEWSLETTER not in shown, shown


CARD_LINE = "- Bring your membership card to the branch."
HELPLINE = "Call our helpline on 0800 555 0100 any day."


def test_a_line_repeated_across_a_site_inside_a_list_is_found_and_dropped() -> None:
    """A list is one paragraph, a line per item; a line the site repeats as one item of a list on every page is still
    a repeated line, and dropping it leaves the page's own items."""
    firsts = [
        CARD_LINE,
        "- Order a replacement card from your account page.",
        "- Tell us your new address within a month.",
    ]
    docs: list[ParsedDocument] = []
    for number, first in enumerate(firsts):
        builder = DocumentBuilder()
        builder.heading(f"Branch help {number}", 1)
        builder.paragraph(f"{first}\n- {HELPLINE}")
        source = SourceMetadata(filename=f"help-{number}.html", mime_type="text/html", size_bytes=0)
        docs.append(builder.build(title=f"Branch help {number}", source=source))
    found = repeated([lines_of(d) for d in docs])
    assert line_digest(HELPLINE) in found, found
    cleaned = without(docs[0], set(found))
    shown = [b.text for s in cleaned.sections for b in s.blocks if isinstance(b, Paragraph)]
    assert shown == [CARD_LINE] and cleaned.removed_chars > 0, (shown, cleaned.removed_chars)


def test_the_document_view_hides_a_repeated_line_inside_a_list() -> None:
    """Search leaves out a list line the site repeats on every page; a document view that still shows it tells a
    person the line was indexed."""
    digest = line_digest(HELPLINE)
    assert digest is not None
    block: Json = {"id": "p1.b0", "kind": "paragraph", "text": f"{CARD_LINE}\n- {HELPLINE}", "box": [0, 0, 1, 1]}
    answer: Json = {"status": "done", "facts": {}, "pages": [{"number": 1, "source": "text", "blocks": [block]}]}
    got = item_text("it1", "f1", "text/html", answer, Cleaning(site_repeats=True), repeats=[digest])
    shown = [b["text"] for b in _blocks(got)]
    assert shown == [CARD_LINE], shown
