"""An accurate extraction of a file a knowledge read already described keeps no reading of its own: it uses the
stored described one, so the file holds one reading of its pages and no second copy that a picture read could reach."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.picture_reading import PictureReading
from ops_documents.store.readings import documents_readings

from .conftest import OPS, Make
from .test_picture_reading import Policy, Seeing, pdf, read_all
from .test_vision_reader import RATE, Allow, Models, need


async def test_an_accurate_extraction_adds_no_plain_reading_beside_the_knowledge_one(
    make: Make, engine: AsyncEngine
) -> None:
    need("tesseract")
    s = make(Models(), None, pictures=PictureReading(Seeing(), Policy()))
    s.extractor.page_image_policy = Allow()
    r = documents_readings.c
    async with s.client as c:
        fid = await s.stored(pdf("picture"), name="diagram.pdf", mime="application/pdf")
        await read_all(s, c, fid, ocr="auto")
        async with engine.begin() as conn:
            before = set((await conn.execute(sa.select(r.settings_key).where(r.tenant_id == s.tenant))).scalars())
        asked = await c.post(
            "/v1/documents/extractions", json={"fileId": fid, "fields": RATE, "pageImages": True}, headers=OPS
        )
        async with engine.begin() as conn:
            after = set((await conn.execute(sa.select(r.settings_key).where(r.tenant_id == s.tenant))).scalars())
    assert asked.status_code == 200, asked.text
    added = sorted(after - before)
    assert not [k for k in added if not k.endswith(":v:extract-vision")], (
        f"extraction kept readings besides its converted Markdown: {added} (knowledge read: {sorted(before)})"
    )
