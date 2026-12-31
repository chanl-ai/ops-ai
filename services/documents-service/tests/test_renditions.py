"""Word files and decks drawn as pages, by failure mode: a deck's picture slide stays empty although its drawn page
shows the diagram; a Word paragraph lands on the wrong drawn page, so highlighting it shows the wrong page; one drawn
on no page is said to be on the page of the one before it; the file is drawn again on every reading; turning the
converter on keeps serving the text-only reading; and a converter that is off or fails fails the reading instead of
leaving it as text. The converter is faked at its HTTP edge with a real PDF of the same pages; the worker itself is
run for real by the use case."""

from __future__ import annotations

import asyncio
import io
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from docx import Document
from PIL import Image
from pptx import Presentation
from pptx.util import Inches
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas

from ops_documents import renditions
from ops_documents.picture_reading import PictureReading
from ops_documents.renditions import DOCX, PPTX, ConverterError, HttpConverter, Renditions
from ops_files_client import FileNotFound
from ops_identity import ServiceClient
from ops_service_kit.settings import Settings

from .conftest import OPS, Make
from .test_picture_reading import DIAGRAM, Policy, Seeing, read_all
from .test_picture_reading import _diagram as diagram  # pyright: ignore[reportPrivateUsage]

DECK_SLIDES = ("Claims intake review", None, "Next steps for the event queue")
NOTE_PAGES = ("Decision: we move refunds to the event queue in March.", "Open risks: the adjusters' tool lags a day.")


def deck() -> bytes:
    """Three slides; the second is only a picture."""
    prs = Presentation()
    for title in DECK_SLIDES:
        slide = prs.slides.add_slide(prs.slide_layouts[5 if title else 6])
        if title:
            heading = slide.shapes.title
            assert heading is not None
            heading.text = title
        else:
            png = io.BytesIO()
            Image.new("RGB", (90, 50), "white").save(png, "PNG")
            png.seek(0)
            slide.shapes.add_picture(png, Inches(1), Inches(1))
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def note(*texts: str) -> bytes:
    doc = Document()
    for text in texts or NOTE_PAGES:
        doc.add_paragraph(text)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def drawn(*pages: str | None) -> bytes:
    """The PDF the worker would draw: one page per entry, its text, or the diagram for None."""
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=LETTER)
    for text in pages:
        if text is None:
            c.drawImage(diagram(), 72, 300, width=450, height=250)  # pyright: ignore[reportUnknownMemberType]
        else:
            c.drawString(72, 700, text)
        c.showPage()
    c.save()
    return buf.getvalue()


class Converter:
    """The worker's HTTP edge: answers each file with the PDF of its pages, or fails."""

    def __init__(self, fails: bool = False, status: int = 504) -> None:
        self.fails, self.calls, self.status = fails, 0, status

    async def to_pdf(self, data: bytes, *, name: str) -> bytes:
        self.calls += 1
        if self.fails:
            raise ConverterError(f"the converter answered {self.status}", status=self.status)
        return drawn(*DECK_SLIDES) if name.endswith(".pptx") else drawn(*NOTE_PAGES)


async def test_a_deck_picture_slide_is_described_from_its_drawn_page_and_drawn_once(make: Make) -> None:
    model, converter = Seeing(), Converter()
    s = make(pictures=PictureReading(model, Policy()), converter=converter)
    fid = await s.stored(deck(), name="review.pptx", mime=PPTX)
    async with s.client as c:
        first = await read_all(s, c, fid)
        again = await read_all(s, c, fid, sensitivity="confidential")
        image = await c.get(f"/v1/documents/readings/{fid}/pages/2/image", headers=OPS)
    slide = first["pages"][1]
    assert slide["source"] == "model" and slide["blocks"][0]["readBy"] == "model", slide
    assert DIAGRAM in slide["text"] and len(model.calls) == 2, "the picture slide is sent once per reading"
    assert all(b["box"] == [0.0, 0.0, 1.0, 1.0] for p in first["pages"] for b in p["blocks"]), "whole-slide boxes"
    rendition = first["renditionId"]
    assert rendition and again["renditionId"] == rendition and converter.calls == 1, "drawn once per content"
    assert s.files.files[rendition]["purpose"] == "knowledge_rendition"
    assert image.status_code == 200 and image.headers["content-type"] == "image/png", image.text


async def test_a_word_paragraph_lands_on_the_page_it_is_drawn_on(make: Make) -> None:
    s = make(converter=Converter())
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await read_all(s, c, fid)
    on = [[b["text"] for b in p["blocks"]] for p in got["pages"]]
    assert on == [[NOTE_PAGES[0]], [NOTE_PAGES[1]]], on
    assert got["facts"]["paged"] is True and got["facts"]["pageCount"] == 2


async def test_a_word_table_lands_on_the_page_it_is_drawn_on(make: Make) -> None:
    """Cells that wrap are drawn a line of each at a time, so the table's opening words are on its page in another
    order than the file has them."""
    doc = Document()
    doc.add_paragraph("Fees are reviewed each spring.")
    rows = (("Service", "Cost"), ("Wire transfer to a bank abroad", "18 dollars for each transfer"))
    table = doc.add_table(rows=len(rows), cols=2)
    for row, cells in zip(table.rows, rows, strict=True):
        for cell, text in zip(row.cells, cells, strict=True):
            cell.text = text
    doc.add_paragraph("Ask a manager to waive one.")
    data = io.BytesIO()
    doc.save(data)

    class Drawn(Converter):
        async def to_pdf(self, data: bytes, *, name: str) -> bytes:
            told = "Service   Cost   Wire transfer to   18 dollars for   a bank abroad   each transfer"
            return drawn("Fees are reviewed each spring.", told, "Ask a manager to waive one.")

    s = make(converter=Drawn())
    fid = await s.stored(data.getvalue(), name="fees.docx", mime=DOCX)
    async with s.client as c:
        got = await read_all(s, c, fid)
    on = [" ".join(b["text"] for b in p["blocks"]) for p in got["pages"]]
    assert [("spring" in t, "Wire transfer" in t, "waive" in t) for t in on] == [
        (True, False, False),
        (False, True, False),
        (False, False, True),
    ], on


async def test_a_word_paragraph_drawn_on_no_page_keeps_its_place_and_says_so(make: Make) -> None:
    """A paragraph whose words are on no drawn page was given the page of the one before it, so its citation named a
    page it is not on. It stays where it is read, marked as unplaced and with no box, and the reading counts it."""
    hidden = "Tracked comment: legal still has to approve this wording."
    s = make(converter=Converter())
    fid = await s.stored(note(NOTE_PAGES[0], hidden, NOTE_PAGES[1]), name="commented.docx", mime=DOCX)
    whole = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await read_all(s, c, fid)
        all_placed = await read_all(s, c, whole)
    page = [0.0, 0.0, 1.0, 1.0]
    on = [[(b["text"], b.get("unplaced"), b["box"]) for b in p["blocks"]] for p in got["pages"]]
    assert on == [[(NOTE_PAGES[0], False, page), (hidden, True, None)], [(NOTE_PAGES[1], False, page)]], on
    assert [r["facts"].get("unplacedBlocks") for r in (got, all_placed)] == [1, 0], (got["facts"], all_placed["facts"])


async def test_an_old_binary_word_file_is_read_from_its_drawing_instead_of_refused(make: Make) -> None:
    """A .doc has no text reader here, so without the drawing it fails as an old format; drawn, its pages read."""
    s = make(converter=Converter())
    fid = await s.stored(
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 card decline", name="Card Decline.doc", mime="application/msword"
    )
    async with s.client as c:
        got = await read_all(s, c, fid)
    assert got["status"] == "done", got
    assert [p["text"] for p in got["pages"]] == list(NOTE_PAGES), got["pages"]


async def test_a_drawing_keeps_the_sensitivity_of_the_file_it_was_drawn_from(make: Make) -> None:
    s = make(converter=Converter())
    fid = await s.stored(note(), name="salaries.docx", mime=DOCX, sensitivity="restricted")
    async with s.client as c:
        got = await read_all(s, c, fid, sensitivity="restricted")
    assert s.files.files[got["renditionId"]]["sensitivity"] == "restricted"


async def test_a_drawing_over_the_page_limit_is_read_as_text_only(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(renditions, "MAX_PAGES", 1)
    s = make(converter=Converter())
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await read_all(s, c, fid)
    assert got["status"] == "done" and got["renditionId"] is None, got
    assert [b["text"] for p in got["pages"] for b in p["blocks"]] == list(NOTE_PAGES)


async def test_a_drawing_that_cannot_be_opened_is_read_as_text_only(make: Make) -> None:
    """An encrypted or damaged PDF from the converter leaves the file's text readable, not a failed reading."""

    class Damaged(Converter):
        async def to_pdf(self, data: bytes, *, name: str) -> bytes:
            self.calls += 1
            return b"%PDF-1.7 not a document"

    s = make(converter=Damaged())
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await read_all(s, c, fid)
    assert got["status"] == "done" and got["renditionId"] is None, got
    assert [b["text"] for p in got["pages"] for b in p["blocks"]] == list(NOTE_PAGES)


@pytest.mark.parametrize("converter", [None, Converter(fails=True)], ids=["off", "failing"])
async def test_without_a_drawing_the_file_still_shows_its_text(make: Make, converter: Any) -> None:
    s = make(converter=converter)
    fid = await s.stored(deck(), name="review.pptx", mime=PPTX)
    async with s.client as c:
        got = await read_all(s, c, fid)
    assert got["status"] == "done" and got["renditionId"] is None, got
    assert got["pages"][0]["text"].startswith(DECK_SLIDES[0]), got["pages"]
    slide = got["pages"][1]
    assert slide["source"] == "none" and "not described" in (slide["unreadReason"] or ""), slide


async def test_turning_the_converter_on_draws_a_file_read_without_it(make: Make) -> None:
    s = make()
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    readings = s.extractor.readings
    assert readings is not None
    async with s.client as c:
        before = await read_all(s, c, fid)
        s.files.clean_on_write = ("knowledge_rendition",)
        writer = s.files.client(service="documents", scopes=["files:create", "files:view"])
        readings.renditions = Renditions(Converter(), writer, scan_wait_s=0.2, scan_poll_s=0.02)
        after = await read_all(s, c, fid)
    assert before["renditionId"] is None and after["renditionId"], after


async def ask(s: Any, c: httpx.AsyncClient, fid: str, *, after_h: float, start: datetime) -> dict[str, Any]:
    """A knowledge read asked `after_h` hours after the first: the answer at once, before any drawing it starts."""
    s.extractor.readings.clock = lambda: start + timedelta(hours=after_h)
    asked = {"fileId": fid, "ocr": "off", "pictureSensitivity": "internal"}
    got = await c.post("/v1/documents/readings", json=asked, headers=OPS)
    assert got.status_code == 200, got.text
    return got.json()["data"]


async def test_a_failed_drawing_is_drawn_again_after_its_wait_while_the_text_reading_keeps_answering(
    make: Make,
) -> None:
    """A converter that was down leaves the file read as text. An ask after the wait keeps answering that reading
    while the file is drawn in the background; a drawing that fails again changes nothing, and one that works gives
    the pages a first drawn reading has. Two asks at once draw once."""
    converter = Converter(fails=True)
    s = make(converter=converter)
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    readings = s.extractor.readings
    assert readings is not None
    start = readings.clock()
    async with s.client as c:
        text = await read_all(s, c, fid)
        same_day = await ask(s, c, fid, after_h=2, start=start)
        down = await asyncio.gather(*(ask(s, c, fid, after_h=25, start=start) for _ in range(2)))
        await readings.drain()
        still = await ask(s, c, fid, after_h=26, start=start)
        converter.fails = False
        drawing = await ask(s, c, fid, after_h=50, start=start)
        await readings.drain()
        drawn_now = await read_all(s, c, fid)
    assert text["renditionId"] is None and converter.calls == 3, (text, converter.calls)
    for answer in (same_day, *down, still, drawing):
        assert answer["status"] == "done" and answer["pages"] == text["pages"] and answer["renditionId"] is None
    on = [[b["text"] for b in p["blocks"]] for p in drawn_now["pages"]]
    assert drawn_now["renditionId"] and on == [[NOTE_PAGES[0]], [NOTE_PAGES[1]]], drawn_now


@pytest.mark.parametrize(("status", "calls"), [(502, 3), (504, 3), (422, 1)])
async def test_a_drawing_is_tried_again_at_most_its_tries_and_never_after_the_converter_refuses_the_file(
    make: Make, status: int, calls: int
) -> None:
    converter = Converter(fails=True, status=status)
    s = make(converter=converter)
    readings = s.extractor.readings
    assert readings is not None and readings.renditions is not None
    readings.renditions.redraw_tries = 2
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    start = readings.clock()
    async with s.client as c:
        await read_all(s, c, fid)
        for day in range(1, 5):
            await ask(s, c, fid, after_h=25 * day, start=start)
            await readings.drain()
    assert converter.calls == calls, converter.calls


async def test_a_drawing_waiting_on_its_scan_keeps_the_reading_waiting_and_is_not_drawn_again(make: Make) -> None:
    converter = Converter()
    s = make(converter=converter, rendition_scan="pending")
    readings = s.extractor.readings
    assert readings is not None and readings.renditions is not None
    readings.renditions.scan_wait_s = 5.0
    fid = await s.stored(deck(), name="review.pptx", mime=PPTX)
    asked = {"ocr": "off", "pictureSensitivity": "internal"}
    async with s.client as c:
        await c.post("/v1/documents/readings", json={"fileId": fid, **asked}, headers=OPS)
        drawn: list[str] = []
        for _ in range(500):  # at most 5 s for the reading to draw the deck
            if drawn := [k for k, f in s.files.files.items() if f["purpose"] == "knowledge_rendition"]:
                break
            await asyncio.sleep(0.01)
        waiting = (await c.get(f"/v1/documents/readings/{fid}", params=asked, headers=OPS)).json()["data"]
        await s.files.client(service="scanner", scopes=["files:decide"]).report_scan(
            s.tenant, drawn[0], status="clean", engine="clamav"
        )
        await readings.drain()
        done = (await c.get(f"/v1/documents/readings/{fid}", params=asked, headers=OPS)).json()["data"]
    assert waiting["status"] in ("queued", "reading"), waiting
    assert done["status"] == "done" and done["renditionId"] == drawn[0], done
    assert converter.calls == 1 and len(drawn) == 1, "drawn once while its scan was waited on"


MACRO_MEMO = (Path(__file__).resolve().parents[3] / "packages/ops_ingest/tests/fixtures/escrow_memo.docm").read_bytes()


async def test_a_macro_enabled_word_file_is_never_sent_to_the_converter(make: Make) -> None:
    # The converter opens a file in an office program, the one place a macro could run.
    converter = Converter()
    s = make(converter=converter)
    mime = "application/vnd.ms-word.document.macroEnabled.12"
    fid = await s.stored(MACRO_MEMO, name="escrow_memo.docm", mime=mime)
    async with s.client as c:
        got = await read_all(s, c, fid)
    assert got["status"] == "done" and got["renditionId"] is None and converter.calls == 0, (converter.calls, got)
    assert "second approver" in got["pages"][0]["blocks"][0]["text"], got


async def test_the_same_file_in_two_teams_gets_a_drawing_each_that_the_other_cannot_read(make: Make) -> None:
    s = make(converter=Converter())
    readings = s.extractor.readings
    assert readings is not None
    ours = await s.stored(deck(), name="review.pptx", mime=PPTX)
    theirs = await s.stored(deck(), name="review.pptx", mime=PPTX, team="team_cards")
    cards = {"X-Team-Id": "team_cards"}
    asked = {"ocr": "off", "pictureSensitivity": "internal"}
    async with s.client as c:
        a = await read_all(s, c, ours)
        await c.post("/v1/documents/readings", json={"fileId": theirs, **asked}, headers=cards)
        await readings.drain()
        b = (await c.get(f"/v1/documents/readings/{theirs}", params=asked, headers=cards)).json()["data"]
    assert a["renditionId"] and b["renditionId"] and a["renditionId"] != b["renditionId"], (a, b)
    assert s.files.files[b["renditionId"]]["team"] == "team_cards"
    with pytest.raises(FileNotFound):
        await s.files.client(service="documents", scopes=["files:view"]).get(s.tenant, "team_cards", a["renditionId"])


async def test_the_converter_is_called_on_its_endpoint_with_no_token_and_a_bad_answer_is_text_only() -> None:
    # The worker holds no keys, so a token sent to it is a credential handed to a sandbox for nothing.
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"<html>a proxy page</html>")

    settings = Settings(environment="dev", documents_converter_url="http://127.0.0.1:9")
    assert settings.endpoint("documents_converter").timeout_s == 120.0
    mocked = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://converter")
    worker = ServiceClient.for_settings(settings, mocked, service="documents", audience="documents_converter")
    with pytest.raises(ConverterError, match="answered 200"):
        await HttpConverter(worker).to_pdf(b"PK", name="Q3 plan.docx")
    assert seen[0].url.params["name"] == "Q3 plan.docx" and "authorization" not in seen[0].headers
    unreachable = ServiceClient.for_settings(settings, service="documents", audience="documents_converter")
    with pytest.raises(ConverterError, match="could not be reached"):
        await HttpConverter(unreachable).to_pdf(b"PK", name="Q3 plan.docx")


async def test_a_converter_that_takes_too_long_to_answer_leaves_the_file_read_as_text_only(make: Make) -> None:
    """The worker answered nothing within the endpoint's timeout (a conversion past its time): that is not a refused
    file and not a busy one, so the reading finishes as text and the file is drawn again on a later ask, instead of
    the timeout escaping the converter and failing the reading."""

    def never_answers(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("the worker did not answer in time", request=request)

    settings = Settings(environment="dev", documents_converter_url="http://127.0.0.1:9")
    mocked = httpx.AsyncClient(transport=httpx.MockTransport(never_answers), base_url="http://converter")
    worker = ServiceClient.for_settings(settings, mocked, service="documents", audience="documents_converter")
    s = make(converter=HttpConverter(worker))
    fid = await s.stored(note(), name="decision.docx", mime=DOCX)
    async with s.client as c:
        got = await read_all(s, c, fid)
    assert got["status"] == "done" and got["renditionId"] is None, got
    assert [b["text"] for p in got["pages"] for b in p["blocks"]] == list(NOTE_PAGES)
