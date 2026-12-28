"""A long PDF of plain text, by failure mode: reading it takes more memory than the documents service is given, so the
service is stopped in the middle; measuring the whole file counts as the first page's time, so past the page time
limit every page of the file is left unread."""

from __future__ import annotations

import io
import subprocess
import sys

from reportlab.pdfgen.canvas import Canvas

from .conftest import OPS, Make
from .test_extractions import Floor, Models

# The documents service's memory limit (deploy/k8s/base/documents/workload.yaml).
LIMIT_MB = 512
READ_ALL = """
import resource, sys
from ops_ingest.reading import open_file
from ops_ingest.reading.models import ReadingSettings
with open_file(sys.stdin.buffer.read(), filename="long.pdf", mime_type="application/pdf",
               settings=ReadingSettings(ocr="auto")) as reader:
    for n in range(1, reader.facts.page_count + 1):
        assert f"{n}.0 The" in reader.page(n).text
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024)))
"""


def text_pdf(pages: int) -> bytes:
    """`pages` pages of about 3,000 characters each."""
    out = io.BytesIO()
    canvas = Canvas(out)
    for n in range(1, pages + 1):
        for line in range(32):
            words = f"{n}.{line} The account holder agrees to the terms set out in this section and each later one."
            canvas.drawString(36, 780 - line * 14, words)
        canvas.showPage()
    canvas.save()
    return out.getvalue()


def test_a_100_page_text_pdf_is_read_within_the_services_memory() -> None:
    read = subprocess.run([sys.executable, "-c", READ_ALL], input=text_pdf(100), capture_output=True, check=True)
    peak = int(read.stdout)
    assert peak < LIMIT_MB, f"reading 100 pages took {peak} MB of the {LIMIT_MB} MB the service has"


async def test_a_file_slow_to_measure_keeps_its_pages(make: Make) -> None:
    s = make(Models(), Floor())
    readings = s.extractor.readings
    assert readings is not None
    # Several times one page, a pause of the runtime included; measuring all 30 takes longer.
    readings.page_timeout_s = 0.5
    async with s.client as c:
        fid = await s.stored(text_pdf(30), name="long.pdf", mime="application/pdf")
        asked = await c.post("/v1/documents/readings", json={"fileId": fid}, headers=OPS)
        assert asked.status_code == 202, asked.text
        await readings.drain()
        body = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    unread = [p["number"] for p in body["pages"] if p["source"] == "none"]
    assert (body["status"], unread) == ("done", []), body["pages"][0]["unreadReason"]
