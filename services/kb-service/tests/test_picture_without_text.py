"""A PDF that is only a drawing, by failure mode: with no words in it and no description of its pictures, the file shows
as a failed document with a PDF parse error, so a person fixes a file that is not broken. With page pictures off,
documents-service rewrites each unread page's reason, and the drawing fails as a document with no readable text;
drawings have the same empty text, so all but one in a base are left out of search as copies, or a drawing put back
after a newer file failed keeps the failed file's digest, so the failed file is refused elsewhere as its copy."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_ingest.reading.models import NOT_DESCRIBED
from ops_kb.files import KnowledgeFiles

from .conftest import kb_client
from .pdfs import blank_scan_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_cleaning import items_of, source_in
from .test_sync import file_source, upload

NO_TEXT_FOUND = re.compile(r"no text (was )?found", re.IGNORECASE)


class _NoWords:
    """OCR that finds no words, so the page is a drawing whether or not Tesseract is installed here."""

    def image_to_words(self, image: object) -> list[Any]:
        del image
        return []


class _PicturesOff(LocalReadings):
    """The reading as documents-service answers it for a team that does not send page pictures to a model: each unread
    page's reason is rewritten and its code is kept."""

    async def _made(self, tenant: str, team: str, file_id: str, *, ocr: str) -> dict[str, Any]:
        answer = await super()._made(tenant, team, file_id, ocr=ocr)
        for page in answer["pages"]:
            if page["source"] == "none":
                page["unreadReason"] = f"{NOT_DESCRIBED}this team does not send page pictures to a model."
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


def _drawing_of(boxes: int) -> bytes:
    """A one-page PDF of boxes and no words; a different count is a different file."""
    page = Image.new("L", (620, 877), 255)
    for n in range(boxes):
        ImageDraw.Draw(page).rectangle([60, 80 + 150 * n, 300, 180 + 150 * n], outline=0, width=3)
    out = io.BytesIO()
    page.save(out, "PDF", resolution=75.0)
    return out.getvalue()


async def test_two_different_drawings_in_one_base_are_not_taken_for_copies_of_each_other(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = LocalReadings(intake, engine=_NoWords())
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        owner = "james@harborpine.example"
        base = data(await client.post("/v1/knowledge-bases", json={"name": "Site plans", "owner": owner}), 201)
        body = {"type": "file", "name": "Plans", "owner": owner, "kbIds": [base["id"]]}
        src = data(await client.post("/v1/sources", json=body), 201)
        await upload(client, src["id"], "floor-plan.pdf", _drawing_of(1))
        await upload(client, src["id"], "roof-plan.pdf", _drawing_of(3))
        await client.post(f"/v1/sources/{src['id']}/sync")
        items = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
    shown = [(i["title"], i["status"], i.get("duplicateOf"), i.get("warning")) for i in items]
    assert len(items) == 2 and all(i["status"] == "indexed" and "duplicateOf" not in i for i in items), shown
    assert all(NO_TEXT_FOUND.search(str(i.get("warning"))) for i in items), shown


class _Breaks(LocalReadings):
    """Readings that fail while `broken` is set, as a file does when its OCR is not there."""

    broken = False

    async def reading(self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None) -> Any:
        if self.broken:
            head = {"fileId": file_id, "readerVersion": "reading-1", "settings": {"ocr": ocr, "language": "eng"}}
            return {**head, "status": "failed", "error": {"code": "ocr_unavailable", "message": "no OCR"}}
        return await super().reading(tenant, team, file_id, ocr=ocr, pictures=pictures)


async def test_a_drawing_put_back_after_a_failed_one_is_not_a_copy_of_the_failed_one(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    intake = KnowledgeFiles(tmp_path)
    readings = _Breaks(intake, engine=_NoWords())
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        base = {"name": "Site plans", "owner": "james@harborpine.example"}
        kb = data(await client.post("/v1/knowledge-bases", json=base), 201)["id"]
        plans = (await source_in(client, [kb], "Plans"))["id"]
        one, three = _drawing_of(1), _drawing_of(3)  # made once: a PDF carries the time it was written

        async def put(source: str, name: str, drawing: bytes) -> dict[str, Any]:
            await upload(client, source, name, drawing)
            data(await client.post(f"/v1/sources/{source}/sync"))
            [item] = await items_of(client, source)
            return item

        await put(plans, "floor-plan.pdf", one)
        readings.broken = True
        failed = await put(plans, "floor-plan.pdf", three)
        assert (failed["status"], failed["version"]) == ("failed", "v1"), failed
        readings.broken = False
        back = await put(plans, "floor-plan.pdf", one)
        others = (await source_in(client, [kb], "Other plans", cleaning={"duplicates": "skip"}))["id"]
        other = await put(others, "roof-plan.pdf", three)
        items = [*await items_of(client, plans), other]
    assert back["version"] == "v1", back  # the current version's file again, so no new version
    shown = [(i["title"], i["status"], i.get("duplicateOf"), i.get("warning")) for i in items]
    assert all(i["status"] == "indexed" and "duplicateOf" not in i for i in items), shown
