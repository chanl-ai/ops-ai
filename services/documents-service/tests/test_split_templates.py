"""A packet holding two documents of one templated form (F11): each document is read from the template against its own
pages, so the second one is not given the values printed on the first."""

from __future__ import annotations

import io
from typing import Any

from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas

from .conftest import OPS, Make
from .test_extractions import Floor
from .test_splits import PDF, all_read, settled, start
from .test_templates import INVOICE_LABELS, MASTER, OTHER, data, with_template


def two_invoices() -> bytes:
    """MASTER on page 1 and OTHER on page 2, each printed as test_templates prints one invoice."""
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=LETTER)
    for n, values in enumerate((MASTER, OTHER), start=1):
        c.setFont("Helvetica-Bold", 16)
        c.drawString(72, LETTER[1] - 70, f"INVOICE {n}")
        c.setFont("Helvetica", 12)
        for i, (label, key) in enumerate(INVOICE_LABELS):
            y = LETTER[1] - 130 - 32 * i
            c.drawString(72, y, label)
            c.drawString(240, y, values[key])
        c.showPage()
    c.save()
    return buf.getvalue()


class SplitOnly:
    """Splits the packet into its two invoices; a read that reaches the model is counted and finds nothing."""

    def __init__(self) -> None:
        self.reads = 0

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kwargs: Any) -> Any:
        if "segments" in schema["properties"]:
            return {"segments": [{"typeId": "supplier_invoice", "pages": [n], "quote": f"INVOICE {n}"} for n in (1, 2)]}
        self.reads += 1
        return {k: {"value": None, "quote": None, "page": None} for k in schema["properties"]}


async def test_two_invoices_of_one_template_in_a_packet_each_read_their_own_values(make: Make) -> None:
    models = SplitOnly()
    s = make(models, Floor(0.8))
    async with s.client as c:
        await with_template(c)
        fid = await s.stored(two_invoices(), name="invoices.pdf", mime=PDF)
        sid = await start(c, fid)
        done = await settled(c, sid, all_read)
        assert all_read(done), done
        got = {
            seg["pages"][0]: data(await c.get(f"/v1/documents/extractions/{seg['extractionId']}", headers=OPS))
            for seg in done["segments"]
        }
    numbers = {page: read["fields"]["invoice_no"]["value"] for page, read in got.items()}
    assert numbers == {1: MASTER["invoice_no"], 2: OTHER["invoice_no"]}, got
    assert {r["path"] for r in got.values()} == {"template"} and models.reads == 0, got
