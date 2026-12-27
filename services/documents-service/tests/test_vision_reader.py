"""The reading layer an extraction reads from (ops_documents.markdown): every file becomes annotated Markdown once, two
readers read the fields from it, and a judge settles only the fields in doubt. One test per failure mode, through the
extraction API with models-service faked at its edge: a sideways scan page read empty (1); a Word checkbox, footnote or
struck value lost in conversion (2); an HTML footer's small print dropped (3); a spreadsheet percent read as its stored
fraction (4); a disagreement settled by reformatting the printed value (5); a page dropped after one provider error (6).

Conversion runs the real pandoc and Tesseract: a machine without them skips those tests, and CI, which installs them,
fails instead of skipping."""

from __future__ import annotations

import base64
import io
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import openpyxl
import pytest
import sqlalchemy as sa
from PIL import Image
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.store.readings import documents_reading_pages, documents_readings
from ops_service_kit.model_calls import ModelCallError

from .conftest import OPS, Make

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
RATE = [{"key": "rate", "label": "Interest rate", "type": "text", "required": True}]


def need(binary: str) -> None:
    if shutil.which(binary) is None:
        if os.environ.get("CI"):
            pytest.fail(f"{binary} is not installed; CI installs it for documents-service")
        pytest.skip(f"{binary} is not installed")


class Allow:
    async def allowed(self, tenant: str, team: str) -> bool:
        return True


class Models:
    """models-service at its edge: each step answers from its own script, and every call is kept."""

    def __init__(self, markdown: dict[int, str] | None = None, **steps: Any) -> None:
        self.markdown = markdown or {}
        self.steps = steps
        self.calls: list[dict[str, Any]] = []
        self.fail_once: set[int] = set()
        self.refuse: set[int] = set()
        self.cut: set[int] = set()

    async def structured(
        self, system: str, user: str, schema: dict[str, Any], *, run: str, step: str, tenant: str, usage: Any = None,
        images: Any = (),
    ) -> Any:  # fmt: skip
        self.calls.append({"step": step, "system": system, "user": user, "images": list(images)})
        if step == "read:markdown":
            page = images[0].page
            if page in self.fail_once:
                self.fail_once.discard(page)
                raise ModelCallError("provider error", code="provider_error", status=502)
            if page in self.refuse:
                raise ModelCallError("refused key", code="provider_auth_failed", status=502)
            if page in self.cut:
                raise ModelCallError("cut off", code="reply_cut_off")
            return {"markdown": self.markdown.get(page, f"page {page}")}
        answer = self.steps.get(step.replace(":", "_"))
        if answer is None:
            return {"rate": None}
        return answer

    def seen(self, step: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["step"] == step]


def service(make: Make, models: Models) -> Any:
    s = make(models, None, second_opinion=True)
    s.extractor.page_image_policy = Allow()
    return s


async def extract(s: Any, file_id: str, fields: list[dict[str, Any]] = RATE) -> dict[str, Any]:
    async with s.client as c:
        r = await c.post(
            "/v1/documents/extractions", json={"fileId": file_id, "fields": fields, "pageImages": True}, headers=OPS
        )
    assert r.status_code == 200, r.text
    return r.json()["data"]


def scan_pdf(sideways_page: int | None = None, pages: int = 1) -> bytes:
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=LETTER)
    words = "The quarterly statement lists every deposit withdrawal and fee charged to the account holder"
    for n in range(1, pages + 1):
        if n == sideways_page:
            c.translate(560, 60)
            c.rotate(90)
        c.setFont("Helvetica", 15)
        for i in range(24):
            c.drawString(40, 700 - i * 26 if n != sideways_page else 480 - i * 20, f"{i + 1}. {words}")
        c.showPage()
    c.save()
    return buf.getvalue()


def size(image_part: Any) -> tuple[int, int]:
    url = image_part.part()["image_url"]["url"]
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).size


async def test_a_sideways_scan_page_is_turned_upright_before_the_vision_model_reads_it(make: Make) -> None:
    need("tesseract")
    models = Models({1: "Statement page one", 2: "Statement page two"})
    s = service(make, models)
    fid = await s.stored(scan_pdf(sideways_page=2, pages=2), name="statement.pdf", mime=PDF)
    await extract(s, fid)
    sent = {c["images"][0].page: size(c["images"][0]) for c in models.seen("read:markdown")}
    # Page 1 is upright (taller than wide). Page 2 was drawn on its side, so upright it is wider than tall.
    assert sorted(sent) == [1, 2], models.calls
    assert sent[1][1] > sent[1][0] and sent[2][0] > sent[2][1], sent


def word_file(tmp: Path) -> bytes:
    src = tmp / "offer.md"
    src.write_text(
        "Loan offer\n\n"
        "☒ Fixed rate\n\n☐ Variable rate\n\n"
        "Interest rate: ~~4.5%~~ 3.9%[^1]\n\n"
        "[^1]: The rate holds for 30 days from the date of this offer.\n"
    )
    out = tmp / "offer.docx"
    subprocess.run(["pandoc", str(src), "-o", str(out)], check=True)
    return out.read_bytes()


async def test_a_word_checkbox_footnote_and_struck_value_reach_the_readers(make: Make, tmp_path: Path) -> None:
    need("pandoc")
    models = Models(extract={"rate": {"value": "3.9%", "quote": "3.9%", "page": 1}})
    s = service(make, models)
    fid = await s.stored(word_file(tmp_path), name="offer.docx", mime=DOCX)
    await extract(s, fid)
    [first] = models.seen("extract")
    read = first["user"]
    assert "~~4.5%~~" in read and "☒ Fixed rate" in read and "holds for 30 days" in read, read


async def test_an_html_footers_small_print_reaches_the_readers(make: Make) -> None:
    need("pandoc")
    page = (
        b"<html><body><header><p>Harbor Pine Lending</p></header><main><h1>Rate sheet</h1>"
        b"<p>Our standard personal loan.</p></main>"
        b"<footer><small>Representative rate 2.0% per month. Registered lender no. HPL-40917.</small></footer>"
        b"</body></html>"
    )
    models = Models()
    s = service(make, models)
    fid = await s.stored(page, name="rates.html", mime="text/html")
    await extract(s, fid)
    [first] = models.seen("extract")
    assert "HPL-40917" in first["user"] and "2.0% per month" in first["user"], first["user"]


def percent_sheet() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Product", "Rate"])
    ws.append(["Saver", 0.05])
    ws["B2"].number_format = "0.0%"
    hidden = wb.create_sheet("Workings")
    hidden.append(["Rate", 0.0731])
    hidden.sheet_state = "hidden"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def test_a_spreadsheet_percent_cell_reads_as_shown_not_as_its_stored_fraction(make: Make) -> None:
    models = Models()
    s = service(make, models)
    fid = await s.stored(percent_sheet(), name="rates.xlsx", mime=XLSX)
    await extract(s, fid)
    [first] = models.seen("extract")
    assert "5.0%" in first["user"] and "0.05" not in first["user"], first["user"]
    assert "0.0731" not in first["user"] and "7.3%" not in first["user"], "a hidden sheet is never read"


async def test_readers_that_disagree_go_to_the_judge_whose_printed_value_is_kept_as_printed(make: Make) -> None:
    need("tesseract")
    printed = "Offer date: 04.03.2026"
    due = [{"key": "offered", "label": "Offer date", "type": "date", "required": True}]
    models = Models(
        {1: printed},
        extract={"offered": {"value": "2026-03-04", "quote": printed, "page": 1}},
        extract_second={"offered": {"value": "2026-04-03", "quote": printed, "page": 1}},
        extract_judge={"offered": {"value": "04.03.2026", "quote": printed, "page": 1}},
    )
    s = service(make, models)
    fid = await s.stored(scan_pdf(), name="offer.pdf", mime=PDF)
    body = await extract(s, fid, due)
    [judged] = models.seen("extract:judge")
    assert judged["images"], "the judge sees the page"
    assert "2026-03-04" in judged["user"] and "2026-04-03" in judged["user"], judged["user"]
    field = body["fields"]["offered"]
    assert field["extractedValue"] == "04.03.2026", field
    read = body["reads"]["offered"]
    assert (read["first"], read["second"], read["judge"]) == ("2026-03-04", "2026-04-03", "04.03.2026"), read
    assert "readers disagree" in read["doubts"], read


async def test_a_provider_error_on_one_page_is_retried_and_the_page_is_kept(make: Make) -> None:
    need("tesseract")
    models = Models({1: "Statement page one", 2: "Closing balance 1,204.55"})
    models.fail_once = {2}
    s = service(make, models)
    fid = await s.stored(scan_pdf(pages=2), name="statement.pdf", mime=PDF)
    await extract(s, fid)
    asked = [c["images"][0].page for c in models.seen("read:markdown")]
    assert sorted(asked) == [1, 2, 2], asked
    [first] = models.seen("extract")
    assert "Closing balance 1,204.55" in first["user"], first["user"]


async def test_a_page_the_vision_model_never_read_is_read_again_on_the_next_extraction(make: Make) -> None:
    # The first read's text layer stands in for page 2; keeping it would serve that stand-in to every later read.
    need("tesseract")
    models = Models({1: "Statement page one", 2: "Closing balance 1,204.55"})
    models.refuse = {2}
    s = service(make, models)
    fid = await s.stored(scan_pdf(pages=2), name="statement.pdf", mime=PDF)
    body = {"fileId": fid, "fields": RATE, "pageImages": True}
    async with s.client as c:
        assert (await c.post("/v1/documents/extractions", json=body, headers=OPS)).status_code == 200
        models.refuse.clear()
        assert (await c.post("/v1/documents/extractions", json=body, headers=OPS)).status_code == 200
    asked = [c["images"][0].page for c in models.seen("read:markdown")]
    assert asked.count(2) == 2, asked
    assert "Closing balance 1,204.55" in models.seen("extract")[-1]["user"]


async def test_markdown_kept_under_the_key_before_the_vision_alias_joined_it_is_never_read_again(
    make: Make, engine: AsyncEngine
) -> None:
    # Accurate Markdown kept before the alias was part of its key stands; reading it again would pay for every page.
    need("tesseract")
    models = Models({1: "Statement page one"})
    s = service(make, models)
    fid = await s.stored(scan_pdf(), name="statement.pdf", mime=PDF)
    body = {"fileId": fid, "fields": RATE, "pageImages": True}
    async with s.client as c:
        assert (await c.post("/v1/documents/extractions", json=body, headers=OPS)).status_code == 200
        async with engine.begin() as conn:
            r = documents_readings.c
            kept = (await conn.execute(sa.select(r.settings_key).where(r.tenant_id == s.tenant))).scalars().all()
            for key in [k for k in kept if k.endswith(":v:extract-vision")]:
                for t in (documents_readings, documents_reading_pages):
                    where = sa.and_(t.c.tenant_id == s.tenant, t.c.settings_key == key)
                    await conn.execute(
                        sa.update(t).where(where).values(settings_key=key.removesuffix(":extract-vision"))
                    )
        assert (await c.post("/v1/documents/extractions", json=body, headers=OPS)).status_code == 200
    assert len(models.seen("read:markdown")) == 1, models.seen("read:markdown")


async def test_a_scans_ticked_box_and_signature_are_read_and_a_faint_one_goes_to_a_person(make: Make) -> None:
    need("tesseract")
    page = "[x] Joint account\n[?] Paper statements\nSignature of applicant: [not signed]"
    answers = {
        "joint": {"value": True, "quote": "[x] Joint account", "page": 1},
        "paper": {"value": None, "quote": "[?] Paper statements", "page": 1},
        "signed": {"value": False, "quote": "Signature of applicant: [not signed]", "page": 1},
    }
    models = Models({1: page}, extract=answers, extract_second=answers, extract_judge=answers)
    s = service(make, models)
    fid = await s.stored(scan_pdf(), name="application.pdf", mime=PDF)
    read = await extract(s, fid, [{"key": k, "type": "boolean"} for k in answers])
    fields = read["fields"]
    assert {k: (f["value"], f["needsReview"]) for k, f in fields.items() if k != "paper"} == {
        "joint": (True, False),
        "signed": (False, False),
    }, fields
    assert fields["paper"]["needsReview"] is True, fields["paper"]
    assert fields["paper"]["citation"]["quote"] == "[?] Paper statements", "the person sees which mark"
    [asked] = models.seen("read:markdown")
    assert "[not signed]" in asked["system"] and "[?]" in asked["system"]
