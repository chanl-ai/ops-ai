"""One reading per file for page pictures, by failure mode: extraction reads a picture page again, by OCR and by its own
vision call, instead of using the description a knowledge read already made, so one file costs two picture calls.

The model edge is faked twice, as it is in production: the knowledge reading's model (ops_documents.picture_reading)
and the extractor's vision model (ops_documents.markdown). A picture call is any call of either that carries a page
image."""

from __future__ import annotations

from ops_documents.picture_reading import PictureReading

from .conftest import OPS, Make
from .test_picture_reading import Policy, Seeing, pdf, read_all
from .test_vision_reader import RATE, Allow, Models, need


async def test_a_knowledge_read_and_an_extraction_of_one_file_make_one_picture_call_between_them(make: Make) -> None:
    need("tesseract")
    knowledge, extraction = Seeing(), Models()
    s = make(extraction, None, pictures=PictureReading(knowledge, Policy()))
    s.extractor.page_image_policy = Allow()
    async with s.client as c:
        fid = await s.stored(pdf("picture"), name="diagram.pdf", mime="application/pdf")
        read = await read_all(s, c, fid, ocr="auto")
        asked = await c.post(
            "/v1/documents/extractions", json={"fileId": fid, "fields": RATE, "pageImages": True}, headers=OPS
        )
    assert read["pages"][0]["source"] == "model", "the knowledge read described the picture page"
    assert asked.status_code == 200, asked.text
    by_extraction = [call["step"] for call in extraction.calls if call["images"]]
    assert len(knowledge.calls) + len(by_extraction) == 1, (
        f"knowledge sent {len(knowledge.calls)} picture, extraction sent {len(by_extraction)}: {by_extraction}"
    )
