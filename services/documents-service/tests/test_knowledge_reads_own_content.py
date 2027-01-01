"""What a knowledge base needs from a file's reading, by failure mode: a file an extraction read first answers with
page Markdown the knowledge side's page model refuses, so the file is never indexed; with the converter on, a web page
is read from its drawing and loses the marks cleaning acts on (page furniture, main content); a workbook read from
its drawing loses the names of its sheets; and a sheet that holds only a picture is left out without a word. Each goes
through the reading routes as a knowledge read asks them; the converter and the models are faked at their edges."""

from __future__ import annotations

import io
from typing import Any

import openpyxl
from openpyxl.drawing.image import Image as SheetImage
from PIL import Image
from pydantic import ValidationError

from ops_documents.picture_reading import PictureReading
from ops_ingest.reading import Page, Reading, to_parsed_document

from .conftest import OPS, Make
from .test_pages_first import drawn
from .test_picture_reading import DIAGRAM, Policy, Seeing, read_all
from .test_structured_extraction import leaf
from .test_vision_reader import PDF, XLSX, Allow, Models, need, scan_pdf

CLINIC = (
    b"<html><body><nav><a href='/'>Home</a> <a href='/careers'>Careers at Alder Street Clinic</a></nav>"
    b"<main><h1>Flu vaccines</h1><p>Walk-in flu vaccines run on weekdays from 2 pm to 8 pm.</p></main>"
    b"<footer><p>Alder Street Clinic is registered in Leeds.</p></footer></body></html>"
)


class Converter:
    """The converter worker's edge: the file drawn as one PDF page showing `lines`."""

    def __init__(self, *lines: str) -> None:
        self.lines = lines
        self.names: list[str] = []

    async def to_pdf(self, data: bytes, *, name: str) -> bytes:
        self.names.append(name)
        return drawn(" ".join(self.lines))


def workbook() -> bytes:
    wb = openpyxl.Workbook()
    fees = wb.active
    assert fees is not None
    fees.title = "Freight fees"
    fees.append(["Lane", "Fee"])
    fees.append(["Leeds to Hull", "42.00"])
    limits = wb.create_sheet("Card limits")
    limits.append(["Card", "Daily limit"])
    limits.append(["Standard", "500.00"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def blocks(reading: dict[str, Any]) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = reading.get("pages") or []
    found: list[dict[str, Any]] = []
    for p in pages:
        found.extend(p.get("blocks") or [])
    return found


async def test_a_reading_with_kept_markdown_is_one_the_knowledge_side_can_parse(make: Make) -> None:
    """The pages are parsed with the page model kb-service's reading answer is built from."""
    need("tesseract")
    models = Models({1: "Rate **3.9%**"}, extract={"rate": leaf("3.9%", "Rate 3.9%")})
    s = make(models, None, second_opinion=False)
    s.extractor.page_image_policy = Allow()
    fid = await s.stored(scan_pdf(), name="rate.pdf", mime=PDF)
    async with s.client as c:
        made = await c.post(
            "/v1/documents/extractions",
            json={"fileId": fid, "fields": [{"key": "rate", "type": "text"}], "readingTier": "accurate"},
            headers=OPS,
        )
        assert made.status_code == 200, made.text
        answer = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert answer["status"] == "done" and answer["pages"][0].get("markdown"), answer
    refused: list[str] = []
    for page in answer["pages"]:
        try:
            Page.model_validate(page)
        except ValidationError as e:
            refused.append(f"page {page['number']}: {e.errors()[0]['type']} at {e.errors()[0]['loc']}")
    assert not refused, f"the knowledge side refuses the reading's pages: {refused}"


async def test_a_web_page_read_with_the_converter_on_keeps_its_furniture_and_main_content_marks(make: Make) -> None:
    converter = Converter("Home Careers at Alder Street Clinic", "Flu vaccines", "Walk-in flu vaccines 2 pm to 8 pm")
    s = make(converter=converter)
    fid = await s.stored(CLINIC, name="flu.html", mime="text/html")
    async with s.client as c:
        reading = await read_all(s, c, fid)
    assert reading["status"] == "done", reading
    furniture = sorted(b["text"] for b in blocks(reading) if b.get("furniture"))
    main = [b["text"] for b in blocks(reading) if b.get("main")]
    assert any("Careers" in t for t in furniture) and any("registered in Leeds" in t for t in furniture), furniture
    assert any("2 pm to 8 pm" in t for t in main), main


async def test_a_workbook_read_with_the_converter_on_keeps_the_names_of_its_sheets(make: Make) -> None:
    converter = Converter("Lane Fee Leeds to Hull 42.00", "Card Daily limit Standard 500.00")
    s = make(converter=converter)
    fid = await s.stored(workbook(), name="fees.xlsx", mime=XLSX)
    async with s.client as c:
        reading = await read_all(s, c, fid)
    assert reading["status"] == "done", reading
    sheets = [b.get("sheet") for b in blocks(reading) if b.get("kind") == "table"]
    assert sheets == ["Freight fees", "Card limits"], sheets


def with_picture_sheet() -> bytes:
    """A sheet of rates, a visible sheet with a picture and no cells, and a hidden one like it."""
    wb = openpyxl.load_workbook(io.BytesIO(workbook()))
    for name in ("Flow plan", "Old plan"):
        png = io.BytesIO()
        Image.new("RGB", (90, 50), "white").save(png, "PNG")
        sheet = wb.create_sheet(name)
        sheet.add_image(SheetImage(png), "B2")
    wb["Old plan"].sheet_state = "hidden"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def test_a_sheet_that_holds_only_a_picture_is_described_under_its_own_name(make: Make) -> None:
    model = Seeing()
    s = make(pictures=PictureReading(model, Policy()))
    fid = await s.stored(with_picture_sheet(), name="fees.xlsx", mime=XLSX)
    async with s.client as c:
        reading = await read_all(s, c, fid)
    assert reading["status"] == "done" and len(model.calls) == 1, (reading, len(model.calls))
    assert [p["source"] for p in reading["pages"]] == ["text", "model"], reading["pages"]
    assert [(b["kind"], b["text"], b["readBy"]) for b in reading["pages"][1]["blocks"]] == [
        ("heading", "Flow plan", "text"),
        ("paragraph", DIAGRAM, "model"),
    ]


async def test_a_sheet_whose_picture_no_model_sees_is_named_with_the_reason(make: Make) -> None:
    s = make(pictures=PictureReading(Seeing(), Policy(on=False)))
    fid = await s.stored(with_picture_sheet(), name="fees.xlsx", mime=XLSX)
    async with s.client as c:
        body = await read_all(s, c, fid)
    reading = Reading.model_validate({k: body[k] for k in ("readerVersion", "settings", "facts", "pages")})
    doc = to_parsed_document(reading)
    said = "Flow plan: Not described: this team does not send page pictures to a model."
    assert doc.warnings == [said], (doc.warnings, body["pages"])
