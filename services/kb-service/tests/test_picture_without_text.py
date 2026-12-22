"""A PDF that is only a drawing, by failure mode: with no words in it and no description of its pictures, the file shows
as a failed document with a PDF parse error, so a person fixes a file that is not broken. With page pictures off,
documents-service rewrites each unread page's reason, and the drawing fails as a document with no readable text."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.picture_reading import PictureReading, wants_picture
from ops_ingest.reading import Page
from ops_kb.files import KnowledgeFiles

from .conftest import kb_client
from .pdfs import blank_scan_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_sync import file_source, upload

NO_TEXT_FOUND = re.compile(r"no text (was )?found", re.IGNORECASE)


class _NoWords:
    """OCR that finds no words, so the page is a drawing whether or not Tesseract is installed here."""

    def image_to_words(self, image: object) -> list[Any]:
        del image
        return []


class _PicturesOff(LocalReadings):
    """The reading as documents-service stores it for a team that does not send page pictures to a model: its own
    picture reading has been over every page a picture could add text to."""

    async def _made(self, tenant: str, team: str, file_id: str, *, ocr: str) -> dict[str, Any]:
        answer = await super()._made(tenant, team, file_id, ocr=ocr)
        _, mime, raw = await self.intake.read(tenant, team, file_id)
        off = PictureReading(models=cast(Any, None), policy=None)  # no model is reached: the policy says no first
        for n, page in enumerate(Page.model_validate(p) for p in answer["pages"]):
            if wants_picture(page, mime):
                said, _ = await off.describe(
                    page, data=raw, mime=mime, used=0, sensitivity=None, tenant=tenant, run="reading:test"
                )
                answer["pages"][n] = said.model_dump(mode="json", by_alias=True)
        return answer


async def test_a_pdf_that_is_only_a_drawing_says_no_text_was_found_and_is_not_a_parse_failure(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake, engine=_NoWords())  # no page description: page pictures are off for this team
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        await upload(client, src["id"], "floor-plan.pdf", blank_scan_pdf())
        await client.post(f"/v1/sources/{src['id']}/sync")
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    said = [v for v in item.values() if isinstance(v, str) and NO_TEXT_FOUND.search(v)]
    shown = (item["status"], item.get("errorClass"), item.get("error"), item.get("warning"))
    assert item["status"] != "failed" and "errorClass" not in item, f"status, errorClass, error, warning: {shown}"
    assert said, f"the item shows no line saying no text was found: {shown}"


async def test_with_page_pictures_off_a_drawing_is_still_indexed_and_says_no_text_was_found(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = _PicturesOff(intake, engine=_NoWords())
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        src = await file_source(client)
        await upload(client, src["id"], "floor-plan.pdf", blank_scan_pdf())
        await client.post(f"/v1/sources/{src['id']}/sync")
        item = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"][0]
    shown = (item["status"], item.get("errorClass"), item.get("error"), item.get("warning"))
    assert item["status"] == "indexed" and "errorClass" not in item, f"status, errorClass, error, warning: {shown}"
    assert NO_TEXT_FOUND.search(str(item.get("warning"))), f"the item shows no line saying no text was found: {shown}"
