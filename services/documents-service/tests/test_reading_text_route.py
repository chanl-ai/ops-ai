"""What GET /v1/documents/readings/{fileId} serves for page text, by failure mode: a page the vision model never
transcribed takes every page's Markdown with it, so nobody can see which page was missed or why; the next read takes
a missed page's stand-in text for the model's; a team that masks personal data is shown page Markdown.

Both go through the extraction API and the reading route with models-service faked at its edge. Conversion runs the
real Tesseract: a machine without it skips these tests, and CI, which installs it, fails instead."""

from __future__ import annotations

from typing import Any

import pytest

from ops_documents import extraction

from .conftest import OPS, Make
from .test_ocr_fallback_pages import scanned
from .test_structured_extraction import MARK, leaf, read
from .test_vision_reader import PDF, Allow, Models, need, scan_pdf, service


class Masking:
    """The team's aiStepsMaskPersonalData policy, on or off."""

    def __init__(self, on: bool) -> None:
        self.on = on

    async def masks(self, tenant: str, team: str) -> bool:
        return self.on


async def test_a_page_the_vision_model_missed_is_listed_with_its_reason_and_the_pages_it_read_keep_their_markdown(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    need("tesseract")
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10**9)  # read inline, not queued
    models = Models({1: "Statement page one"}, extract={"mark": leaf("Statement", "Statement page one", 1)})
    models.cut = {2}
    s = service(make, models)
    fid = await s.stored(scanned(scan_pdf(pages=2)), name="statement.pdf", mime=PDF)
    async with s.client as c:
        done = await read(c, fid, fields=MARK)
        got = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
        models.cut, models.markdown[2] = set(), "Statement page two"
        await read(c, fid, fields=MARK)
        again = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert done["status"] == "done", done
    tier: dict[str, Any] = got.get("readingTier") or {}
    tier_pages: list[dict[str, Any]] = tier.get("pages") or []
    listed = {p["page"]: p.get("missed") for p in tier_pages}
    assert listed == {1: None, 2: "reply_cut_off"}, f"every page is listed, the missed one with its ending: {tier}"
    served: list[dict[str, Any]] = got.get("pages") or []
    pages = {p["number"]: p.get("markdown") for p in served}
    assert pages.get(1) == "Statement page one", f"the page the model read keeps its Markdown: {pages}"
    assert again["pages"][1]["markdown"] == "Statement page two", "the next read asks the model for the missed page"
    assert not [p for p in again["readingTier"]["pages"] if p.get("missed")], again["readingTier"]


async def test_a_team_that_sees_personal_data_masked_gets_no_page_markdown_and_is_told_why(make: Make) -> None:
    need("tesseract")
    models = Models({1: "Rate **3.9%**"}, extract={"rate": leaf("3.9%", "Rate 3.9%")})
    s = make(models, None, second_opinion=False)
    s.extractor.page_image_policy = Allow()
    fid = await s.stored(scan_pdf(), name="rate.pdf", mime=PDF)
    async with s.client as c:
        s.extractor.masking = Masking(False)
        r = await c.post(
            "/v1/documents/extractions",
            json={"fileId": fid, "fields": [{"key": "rate", "type": "text"}], "readingTier": "accurate"},
            headers=OPS,
        )
        assert r.status_code == 200, r.text
        shown = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
        s.extractor.masking = Masking(True)
        masked = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert shown["pages"][0].get("markdown") == "Rate **3.9%**", "a team that turned masking off reads its Markdown"
    masked_pages: list[dict[str, Any]] = masked.get("pages") or []
    leaked = [p["number"] for p in masked_pages if p.get("markdown")]
    assert not leaked, f"pages {leaked} still carry Markdown for a team that sees personal data masked"
    assert masked.get("markdownWithheld"), "the reading says why the Markdown is not there"
