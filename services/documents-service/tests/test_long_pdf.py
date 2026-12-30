"""A long PDF of plain text, by failure mode: reading it takes more memory than the documents service is given, so the
service is stopped in the middle; measuring the whole file counts as the first page's time, so past the page time
limit every page of the file is left unread; a measure that overruns is run again after each slow page."""

from __future__ import annotations

import io
import subprocess
import sys
import time

import pytest
from reportlab.pdfgen.canvas import Canvas

from ops_ingest.reading.models import Page
from ops_ingest.reading.pdf import PdfFile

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
# Linux counts the parent's peak into a child's ru_maxrss; VmHWM starts afresh with this program.
if sys.platform == "darwin":
    print(round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)))
else:
    status = open("/proc/self/status").read()
    print(round(int(status.split("VmHWM:")[1].split()[0]) / 1024))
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


async def test_a_measure_that_overran_is_not_run_again(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    measures: list[None] = []
    measure, read_page = PdfFile._measure, PdfFile.page  # pyright: ignore[reportPrivateUsage]

    def slow_measure(self: PdfFile) -> object:
        if getattr(self, "_sizes") is None:  # noqa: B009 - the measure not made yet, wherever it is asked from
            measures.append(None)
            time.sleep(11)
        return measure(self)

    def slow_second_page(self: PdfFile, number: int) -> Page:
        if number == 2:
            time.sleep(3)
        return read_page(self, number)

    monkeypatch.setattr(PdfFile, "_measure", slow_measure)
    monkeypatch.setattr(PdfFile, "page", slow_second_page)
    s = make(Models(), Floor())
    readings = s.extractor.readings
    assert readings is not None
    readings.page_timeout_s = 1.5  # six pages, the fewest that are queued, give measuring 9 seconds
    async with s.client as c:
        fid = await s.stored(text_pdf(6), name="long.pdf", mime="application/pdf")
        await c.post("/v1/documents/readings", json={"fileId": fid}, headers=OPS)
        await readings.drain()
        body = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert [p["source"] for p in body["pages"]] == ["text", "none", "text", "text", "text", "text"]
    assert len(measures) == 1
