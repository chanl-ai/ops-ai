"""Every upload is read as pages (decided 2026-12-12): with the converter on, an office or text file is drawn as a PDF
first and the readers read that PDF's pages, so the vision model sees the same input for every format. One test per
failure mode, through the extraction API with the converter and models-service faked at their edges: a format with no
text reader of its own (.odt) is refused instead of drawn (1); a deck is read from its text only, so a chart's numbers
never reach the vision model (2); a converter that fails stops the read instead of leaving it on the text (3)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas

from ops_documents.renditions import ConverterError

from .conftest import OPS, Make
from .test_vision_reader import RATE, Allow, Models, need, word_file

ODT = "application/vnd.oasis.opendocument.text"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ANSWER = {"rate": {"value": "3.3%", "quote": "3.3%", "page": 2}}


def drawn(*pages: str) -> bytes:
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=LETTER)
    for text in pages:
        c.drawString(72, 700, text)
        c.showPage()
    c.save()
    return buf.getvalue()


class Converter:
    """The converter worker's edge: every file drawn as the same two pages, or a failure."""

    def __init__(self, fails: bool = False) -> None:
        self.fails = fails
        self.names: list[str] = []

    async def to_pdf(self, data: bytes, *, name: str) -> bytes:
        self.names.append(name)
        if self.fails:
            raise ConverterError("the converter answered 504", status=504)
        return drawn("Quarterly revenue chart", "Churn rate 3.3%")


async def extract(s: Any, file_id: str, *, images: bool = True) -> dict[str, Any]:
    """The extraction once read: a file drawn as pages is queued (202), since drawing it takes the converter seconds."""
    async with s.client as c:
        r = await c.post(
            "/v1/documents/extractions", json={"fileId": file_id, "fields": RATE, "pageImages": images}, headers=OPS
        )
        assert r.status_code in (200, 202), r.text
        await s.extractor.drain()
        got = await c.get(f"/v1/documents/extractions/{r.json()['data']['id']}", headers=OPS)
    assert got.status_code == 200, got.text
    return dict(got.json()["data"])


def service(make: Make, models: Models, converter: Converter) -> Any:
    s = make(models, None, second_opinion=True, converter=converter)
    s.extractor.page_image_policy = Allow()
    return s


async def test_an_odt_file_is_drawn_and_its_pages_reach_the_vision_model(make: Make) -> None:
    models, converter = Models({1: "Claim form", 2: "Churn rate 3.3%"}, extract=ANSWER), Converter()
    s = service(make, models, converter)
    fid = await s.stored(b"PK\x03\x04 an OpenDocument text", name="claim.odt", mime=ODT)
    done = await extract(s, fid)
    assert done["status"] == "done", done
    assert converter.names == ["claim.odt"], converter.names
    assert sorted(c["images"][0].page for c in models.seen("read:markdown")) == [1, 2], models.calls


async def test_a_deck_is_read_from_its_drawn_slides_not_its_text(make: Make) -> None:
    models, converter = Models({1: "Revenue chart: Q1 1.2M, Q2 1.5M", 2: "Churn rate 3.3%"}), Converter()
    s = service(make, models, converter)
    fid = await s.stored(b"PK\x03\x04 a deck", name="kpis.pptx", mime=PPTX)
    await extract(s, fid)
    assert sorted(c["images"][0].page for c in models.seen("read:markdown")) == [1, 2], models.calls
    [first] = models.seen("extract")
    assert "Q2 1.5M" in first["user"], first["user"]


async def test_a_failed_drawing_leaves_the_read_on_the_files_own_text(make: Make, tmp_path: Path) -> None:
    need("pandoc")
    models, converter = Models(extract=ANSWER), Converter(fails=True)
    s = service(make, models, converter)
    fid = await s.stored(word_file(tmp_path), name="offer.docx", mime=DOCX)
    done = await extract(s, fid)
    assert done["status"] == "done", done
    assert converter.names == ["offer.docx"], converter.names
    assert models.seen("read:markdown") == [], models.calls
    [first] = models.seen("extract")
    assert "3.9%" in first["user"], first["user"]


class Deny:
    async def allowed(self, tenant: str, team: str) -> bool:
        return False


async def test_with_page_images_off_a_word_file_keeps_its_own_text(make: Make, tmp_path: Path) -> None:
    """A read that sends no page images would read only the drawing's text layer, losing the struck value."""
    need("pandoc")
    models, converter = Models(extract=ANSWER), Converter()
    s = make(models, None, second_opinion=True, converter=converter)
    s.extractor.page_image_policy = Deny()
    fid = await s.stored(word_file(tmp_path), name="offer.docx", mime=DOCX)
    await extract(s, fid, images=False)
    assert converter.names == [], converter.names
    [first] = models.seen("extract")
    assert "~~4.5%~~" in first["user"], first["user"]
