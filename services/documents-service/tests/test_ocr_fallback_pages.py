"""A page the vision model never transcribed that is read from OCR instead, by failure mode: the read done with the page
named nowhere but the per-page reader list, so a person trusts text OCR may have misread as if the model had read it; a
read no reply answered, whose reason names no page. Both go through the extraction API with models-service faked at its
edge. The scan is a two-page picture file: the vision model reads page 1 and is cut off on page 2.

Conversion runs the real Tesseract: a machine without it skips these tests, and CI, which installs it, fails instead."""

from __future__ import annotations

import io
import re
from typing import Any

import pdfplumber
import pytest

from ops_documents import extraction
from ops_service_kit.model_calls import ModelCallError

from .conftest import Make
from .test_structured_extraction import MARK, leaf, read
from .test_vision_reader import PDF, Models, need, scan_pdf, service


def scanned(pdf: bytes) -> bytes:
    """Every page rasterised into an image-only PDF, as a scanner gives it."""
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        shots = [p.to_image(resolution=200).original.convert("L") for p in doc.pages]
    out = io.BytesIO()
    shots[0].save(out, "PDF", save_all=True, append_images=shots[1:], resolution=200.0)
    return out.getvalue()


class AsksCutOff(Models):
    """The vision step answers from its script; every ask for the fields ends cut off."""

    async def structured(self, system: str, user: str, schema: dict[str, Any], **rest: Any) -> Any:
        if rest["step"].startswith("extract"):
            raise ModelCallError("cut off", code="reply_cut_off")
        return await super().structured(system, user, schema, **rest)


def named_as_read_by_ocr(texts: list[str], page: int) -> list[str]:
    return [t for t in texts if re.search(rf"\b{page}\b", t) and "ocr" in t.lower()]


async def test_a_page_read_from_ocr_after_the_vision_model_was_cut_off_on_it_is_named_in_the_reads_warnings(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    need("tesseract")
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10**9)  # read inline, not queued
    models = Models({1: "Statement page one"}, extract={"mark": leaf("Statement", "Statement page one", 1)})
    models.cut = {2}
    s = service(make, models)
    fid = await s.stored(scanned(scan_pdf(pages=2)), name="statement.pdf", mime=PDF)
    async with s.client as c:
        body = await read(c, fid, fields=MARK)
    assert body["status"] == "done", body
    readers = [(p["page"], p["reader"]) for p in body["readingTier"]["pages"]]
    assert readers == [(1, "model"), (2, "ocr")], body["readingTier"]
    warnings: list[str] = body.get("warnings") or []
    assert named_as_read_by_ocr(warnings, 2), f"page 2 is not named as read by OCR: {warnings}"
    assert not named_as_read_by_ocr(warnings, 1), f"page 1 was read by the model: {warnings}"


async def test_a_read_no_reply_answered_names_the_pages_read_from_ocr_in_its_reason(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    need("tesseract")
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10**9)
    models = AsksCutOff({1: "Statement page one"})
    models.cut = {2}
    s = service(make, models)
    fid = await s.stored(scanned(scan_pdf(pages=2)), name="statement.pdf", mime=PDF)
    async with s.client as c:
        body = await read(c, fid, fields=MARK)
    assert (body["status"], body.get("outcome")) == ("done", "review"), body
    assert body["reason"]["code"] == "incomplete_reply", body["reason"]
    message: str = body["reason"]["message"]
    assert named_as_read_by_ocr([message], 2), f"page 2 is not named as read by OCR: {message}"
