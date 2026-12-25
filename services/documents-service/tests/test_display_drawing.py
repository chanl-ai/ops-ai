"""A web page is read from its own content and still drawn, so the viewer keeps a PDF to show."""

from __future__ import annotations

from .conftest import Make
from .test_knowledge_reads_own_content import CLINIC, Converter
from .test_picture_reading import read_all


async def test_a_web_page_read_from_its_own_content_still_names_its_drawing(make: Make) -> None:
    converter = Converter("Flu vaccines")
    s = make(converter=converter)
    fid = await s.stored(CLINIC, name="flu.html", mime="text/html")
    async with s.client as c:
        reading = await read_all(s, c, fid)
    assert converter.names and reading.get("renditionId"), reading
