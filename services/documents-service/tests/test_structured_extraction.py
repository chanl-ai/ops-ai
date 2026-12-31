"""Structured extraction on the reading layer: groups and lists on a document type version, instructions, checks with
an action on failure, the two readers compared cell by cell, a status per leaf and cell, boxes on every leaf and cell,
the reading tier, and row corrections. One test per failure mode, through the routes, with models-service faked at its
edge as `test_vision_reader.py` fakes it (the same `Models` and `service`).

1 an unreadable reply stored as a finished read; 2 a judge's empty answer blanking a value; 3 a bad shape saved;
4 instructions lost; 5 a list of one row or none, or a repeated value boxed in the wrong row; 6 an empty list passing a
sum; 7 a failed check not acted on; 8 a wrong cell with intact arithmetic accepted; 9 reader 2 and the judge shown a
sideways page, or a rotated page's box off its word; 10 an ok verdict over a doubted cell; 11 a flat type's answer
changing shape; 12 the tier resolved in the wrong order, or a default falling to fast without a reason; 13 a leaf with
no word match boxed wrong; 14 a row edit losing the original, skipping the checks or landing on the wrong row; 15 struck
text read as current."""

from __future__ import annotations

import asyncio
import io
import json
from typing import Annotated, Any, cast

import httpx
import pytest
import sqlalchemy as sa
from fastapi import Header, Request
from PIL import Image
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_access.catalogue import encode_grid
from ops_documents import extraction
from ops_documents.errors import FileMissingError
from ops_documents.extraction import PlatformPageImages
from ops_documents.store.extractions import extractions
from ops_extract import shapes
from ops_identity import Principal, ServiceUnreachable, dev_service_signer
from ops_identity.fastapi import current_caller
from ops_identity.testing import service_token
from ops_ingest.reading.models import ReadingError
from ops_store import isolation

from .conftest import OPS, Make
from .test_extraction_set import page as look_alike
from .test_templates import scan
from .test_vision_reader import PDF, Allow, Models, extract, need, scan_pdf, service, size

ITEMS: dict[str, Any] = {
    "key": "line_items",
    "type": "list",
    "label": "Line items",
    "fields": [{"key": "description", "type": "text"}, {"key": "amount", "type": "money"}],
}
TOTAL = {"key": "total", "type": "money", "required": True}
INVOICE = [{"key": "invoice", "type": "text", "required": True}, ITEMS, TOTAL]


class Deny:
    async def allowed(self, tenant: str, team: str) -> bool:
        return False


class TeamTier:
    def __init__(self, tier: str | None) -> None:
        self.value = tier

    async def tier(self, tenant: str, team: str) -> str | None:
        return self.value


def text_pdf(pages: list[list[str]], *, rotate: int = 0) -> bytes:
    """A PDF with a text layer, one line of `pages[n]` per row from the top."""
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=LETTER, invariant=1)
    # reportlab turns a 90 or 270 page by swapping its MediaBox (792 by 612) under /Rotate, so the first line sits an
    # inch below that box's top; at 720 it would fall off the page and no reader could see it.
    top = (612 if rotate % 180 else 792) - 72
    for lines in pages:
        if rotate:
            c.setPageRotation(rotate)
        c.setFont("Helvetica", 14)
        for i, line in enumerate(lines):
            c.drawString(60, top - i * 30, line)
        c.showPage()
    c.save()
    return buf.getvalue()


def row(quote: str, page: int, **cells: Any) -> dict[str, Any]:
    return {"quote": quote, "page": page, "cells": cells}


def leaf(value: Any, quote: str, page: int = 1) -> dict[str, Any]:
    return {"value": value, "quote": quote, "page": page}


async def typed(c: httpx.AsyncClient, fields: list[dict[str, Any]], **version: Any) -> str:
    r = await c.post(
        "/v1/document-types", json={"id": "invoice", "name": "Invoice", "fields": fields, **version}, headers=OPS
    )
    assert r.status_code == 201, r.text
    return "invoice"


async def read(c: httpx.AsyncClient, fid: str, **body: Any) -> dict[str, Any]:
    r = await c.post("/v1/documents/extractions", json={"fileId": fid, "pageImages": True, **body}, headers=OPS)
    assert r.status_code == 200, r.text
    return r.json()["data"]


INVOICE_PAGES = [
    ["Invoice INV-77", "Bolts 4.50", "Nuts 4.50", "Spring washers"],
    ["zinc plated 4.50", "Pins 4.50", "Total 18.00"],
]
INVOICE_ROWS = [
    row("Bolts 4.50", 1, description="Bolts", amount="4.50"),
    row("Nuts 4.50", 1, description="Nuts", amount="4.50"),
    row("Spring washers zinc plated 4.50", 1, description="Spring washers zinc plated", amount="4.50"),
    row("Pins 4.50", 2, description="Pins", amount="4.50"),
]
INVOICE_READ: dict[str, Any] = {
    "invoice": leaf("INV-77", "Invoice INV-77"),
    "line_items": {"rows": INVOICE_ROWS},
    "total": leaf("18.00", "Total 18.00", 2),
}
INVOICE_MD = {1: "\n".join(INVOICE_PAGES[0]), 2: "\n".join(INVOICE_PAGES[1])}


async def test_1_an_unreadable_reply_fails_the_read_and_never_finishes_with_no_fields(make: Make) -> None:
    # model_calls turns a reply that is not JSON into {}: reader 1 and propose must fail on it, not finish ok.
    models = Models(extract={}, extract_reask={}, propose={})
    s = make(models, None)
    fid = await s.stored(b"Invoice INV-77 total 18.00", name="invoice.txt")
    async with s.client as c:
        asked = await c.post("/v1/documents/extractions", json={"fileId": fid, "fields": INVOICE[:1]}, headers=OPS)
        proposed = await c.post("/v1/documents/extractions", json={"fileId": fid, "read": "propose"}, headers=OPS)
    for r in (asked, proposed):
        body: dict[str, Any] = r.json()["data"]
        assert (body["status"], cast(dict[str, Any], body.get("error") or {}).get("code")) == (
            "failed",
            "schema_error",
        ), body


async def test_2_a_judge_with_no_value_keeps_reader_1s_value_in_doubt(make: Make) -> None:
    due = [{"key": "offered", "label": "Offer date", "type": "date", "required": True}]
    printed = "Offer date: 04.03.2026"
    models = Models(
        extract={"offered": leaf("2026-03-04", printed)},
        extract_second={"offered": leaf("2026-04-03", printed)},
        extract_judge={"offered": leaf(None, None)},  # type: ignore[arg-type]
    )
    s = service(make, models)
    fid = await s.stored(printed.encode(), name="offer.txt")
    body = await extract(s, fid, due)
    assert body["fields"]["offered"]["value"] == "2026-03-04", body["fields"]
    assert "offered" in body["needsReview"], body


async def test_3_a_bad_shape_or_an_unsupported_json_schema_is_refused_naming_each_path(make: Make) -> None:
    deep: dict[str, Any] = {
        "key": "a",
        "type": "list",
        "fields": [
            {
                "key": "b",
                "type": "list",
                "fields": [
                    {"key": "c", "type": "list", "fields": [{"key": "d", "type": "list", "fields": [{"key": "e"}]}]}
                ],
            }
        ],
    }
    bad: list[dict[str, Any]] = [
        deep,
        {"key": "empty", "type": "list", "fields": []},
        {"key": "bill_to", "type": "group", "fields": [{"key": "name"}, {"key": "name"}]},
    ]
    schema = {
        "type": "object",
        "properties": {
            "party": {"oneOf": [{"type": "string"}, {"type": "number"}]},
            "extra": {"type": "object", "patternProperties": {"^x": {"type": "string"}}},
        },
    }
    s = make(Models(), None)
    async with s.client as c:
        shaped = await c.post("/v1/document-types", json={"id": "bad_shape", "name": "T", "fields": bad}, headers=OPS)
        imported = await c.post(
            "/v1/document-types",
            json={"id": "imported", "name": "U", "fieldsFrom": {"jsonSchema": schema}},
            headers=OPS,
        )
    assert shaped.status_code == 400, shaped.text
    for path in ("a[*].b[*].c[*].d", "empty", "bill_to.name"):
        assert path in shaped.text, (path, shaped.text)
    assert imported.status_code == 400, imported.text
    for pointer in ("/properties/party/oneOf", "/properties/extra/patternProperties"):
        assert pointer in imported.text, (pointer, imported.text)


async def test_4_instructions_carry_to_the_next_version_and_reach_every_reader(make: Make) -> None:
    note = "The department is the name in the export title."
    models = Models(
        extract={"invoice": leaf("INV-77", "Invoice INV-77")},
        extract_second={"invoice": leaf("INV-78", "Invoice INV-77")},
        extract_judge={"invoice": leaf("INV-77", "Invoice INV-77")},
    )
    s = service(make, models)
    fid = await s.stored(b"Invoice INV-77", name="invoice.txt")
    async with s.client as c:
        tid = await typed(c, INVOICE[:1], instructions=note)
        r = await c.post(f"/v1/document-types/{tid}/versions", json={"fields": INVOICE[:1]}, headers=OPS)
        assert r.status_code == 201, r.text
        assert r.json()["data"]["instructions"] == note, r.json()["data"]
        await read(c, fid, documentTypeId=tid)
    for step in ("extract", "extract:second", "extract:judge"):
        [call] = models.seen(step)
        assert note in call["user"], (step, call["user"])


async def test_4b_a_judge_answering_json_that_is_no_object_keeps_the_first_read(make: Make) -> None:
    """The judge's reply is JSON a model wrote; a list in place of the object asked must leave reader 1's values,
    on a disagreement and on a failed check alike, and never fail the read."""
    balance = {"id": "runs", "kind": "running_balance", "rows": "lines[*]", "opening": "opening", "amount": "amount",
               "balance": "balance"}  # fmt: skip
    models = Models(
        extract={"invoice": leaf("INV-77", "Invoice INV-77"), **statement("58.00")},
        extract_second={"invoice": leaf("INV-78", "Invoice INV-77"), **statement("58.00")},
        extract_judge=["INV-78"],
    )
    s = service(make, models)
    fid = await s.stored(f"Invoice INV-77\n{STATEMENT_TEXT}".encode(), name="statement.txt")
    async with s.client as c:
        got = await read(c, fid, documentTypeId=await typed(c, INVOICE[:1] + STATEMENT, checks=[balance]))
    assert got["status"] == "done", got.get("error")
    assert got["fields"]["invoice"]["value"] == "INV-77", got["fields"]["invoice"]
    assert got["summary"]["checksFailed"] == ["runs"], got["summary"]
    assert len(models.seen("extract:judge")) == 2, "the disagreement and the failed check each asked the judge"


async def test_5_a_list_over_two_pages_keeps_every_row_and_boxes_each_cell_in_its_own_row(make: Make) -> None:
    need("tesseract")
    models = Models(INVOICE_MD, extract=INVOICE_READ, extract_second=INVOICE_READ)
    s = service(make, models)
    fid = await s.stored(text_pdf(INVOICE_PAGES), name="invoice.pdf", mime=PDF)
    async with s.client as c:
        body = await read(c, fid, documentTypeId=await typed(c, INVOICE))
    items = body["fields"]["line_items"]
    assert [r["description"] for r in items["value"]] == ["Bolts", "Nuts", "Spring washers zinc plated", "Pins"], items[
        "value"
    ]
    amounts = [r["cells"]["amount"] for r in items["rows"]]
    tops = [(a["boxes"][0]["page"], round(a["boxes"][0]["y"], 3)) for a in amounts]
    assert len(set(tops)) == 4, tops  # "4.50" in every row, each boxed on its own row
    wrapped = items["rows"][2]["cells"]["description"]
    assert {b["page"] for b in wrapped["boxes"]} == {1, 2}, wrapped


async def test_6_an_empty_list_fails_its_sum_check_and_goes_to_the_judge(make: Make) -> None:
    empty: dict[str, Any] = {**INVOICE_READ, "line_items": {"rows": []}}
    models = Models(INVOICE_MD, extract=empty, extract_second=empty, extract_judge=INVOICE_READ)
    s = service(make, models)
    fid = await s.stored("\n".join(INVOICE_PAGES[0] + INVOICE_PAGES[1]).encode(), name="invoice.txt")
    check = {"id": "lines_add_up", "kind": "rows_sum", "rows": "line_items[*].amount", "equals": "total"}
    async with s.client as c:
        body = await read(c, fid, documentTypeId=await typed(c, INVOICE, checks=[check]))
    assert models.seen("extract:judge"), "the failed sum sends the list to the judge"
    assert len(body["fields"]["line_items"]["rows"]) == 4, body["fields"]["line_items"]
    assert body["summary"]["checksFailed"] == [], body["summary"]


STATEMENT = [
    {"key": "opening", "type": "money"},
    {
        "key": "lines",
        "type": "list",
        "fields": [
            {"key": "date", "type": "date"},
            {"key": "amount", "type": "money"},
            {"key": "balance", "type": "money"},
        ],
    },
]
# "Fees to date 58.00" is printed, so a reader taking 58.00 as the last balance is grounded on the page: only the
# running balance check can catch it.
STATEMENT_TEXT = "Opening 100.00\n2026-01-02 -10.00 90.00\n2026-01-03 -5.00 85.00\nFees to date 58.00"


def statement(second_balance: str) -> dict[str, Any]:
    return {
        "opening": leaf("100.00", "Opening 100.00"),
        "lines": {
            "rows": [
                row("2026-01-02 -10.00 90.00", 1, date="2026-01-02", amount="-10.00", balance="90.00"),
                row(f"2026-01-03 -5.00 {second_balance}", 1, date="2026-01-03", amount="-5.00", balance=second_balance),
            ]
        },
    }


async def test_7_a_failed_check_is_judged_or_sent_to_review_by_its_action(make: Make) -> None:
    balance = {
        "id": "runs",
        "kind": "running_balance",
        "rows": "lines[*]",
        "opening": "opening",
        "amount": "amount",
        "balance": "balance",
    }
    broken, fixed = statement("58.00"), statement("85.00")
    models = Models(extract=broken, extract_second=broken, extract_judge=fixed)
    s = service(make, models)
    fid = await s.stored(STATEMENT_TEXT.encode(), name="statement.txt")
    async with s.client as c:
        judged = await read(c, fid, documentTypeId=await typed(c, STATEMENT, checks=[balance]))
        r = await c.post(
            "/v1/document-types/invoice/versions",
            json={"fields": STATEMENT, "checks": [{**balance, "onFail": "review"}]},
            headers=OPS,
        )
        assert r.status_code == 201, r.text
        reviewed = await read(c, fid, documentTypeId="invoice")
    assert judged["fields"]["lines"]["value"][1]["balance"] == 85.0, judged["fields"]["lines"]
    assert judged["summary"]["checksFailed"] == [], judged["summary"]
    assert reviewed["summary"]["checksFailed"] == ["runs"], reviewed["summary"]
    assert reviewed["outcome"] == "review"
    assert len(models.seen("extract:judge")) == 1, "onFail review sends nothing to the judge"


async def test_7b_a_check_set_to_reject_fails_the_extraction_naming_it_with_no_judge_or_review(make: Make) -> None:
    balance = {"id": "runs", "kind": "running_balance", "rows": "lines[*]", "opening": "opening", "amount": "amount",
               "balance": "balance", "onFail": "reject"}  # fmt: skip
    broken = statement("58.00")
    models = Models(extract=broken, extract_second=broken, extract_judge=statement("85.00"))
    s = service(make, models)
    fid = await s.stored(STATEMENT_TEXT.encode(), name="statement.txt")
    async with s.client as c:
        r = await c.post(
            "/v1/documents/extractions",
            json={"fileId": fid, "documentTypeId": await typed(c, STATEMENT, checks=[balance])},
            headers={**OPS, "Idempotency-Key": "statement-1"},
        )
        again = await c.post(
            "/v1/documents/extractions",
            json={"fileId": fid, "documentTypeId": "invoice"},
            headers={**OPS, "Idempotency-Key": "statement-1"},
        )
    body = r.json()["data"]
    assert (body["status"], body["error"]["code"], body["error"]["details"]) == ("failed", "check_rejected", ["runs"])
    assert again.json()["data"]["id"] == body["id"] and again.json()["data"]["status"] == "failed", again.text
    assert models.seen("extract:judge") == [] and len(models.seen("extract")) == 1, "nothing judged or read again"


async def test_8_a_wrong_date_cell_with_intact_arithmetic_is_judged_and_kept_as_printed(make: Make) -> None:
    first = statement("85.00")
    second = statement("85.00")
    second["lines"]["rows"][0]["cells"]["date"] = "2026-01-01"
    judge = {
        "lines": {
            "rows": [
                row("2026-01-02 -10.00 90.00", 1, date="02.01.2026", amount="-10.00", balance="90.00"),
                first["lines"]["rows"][1],
            ]
        }
    }
    models = Models(extract=first, extract_second=second, extract_judge=judge)
    s = service(make, models)
    fid = await s.stored(STATEMENT_TEXT.encode(), name="statement.txt")
    async with s.client as c:
        body = await read(c, fid, documentTypeId=await typed(c, STATEMENT))
    [asked] = models.seen("extract:judge")
    assert "2026-01-01" in asked["user"] and "2026-01-02" in asked["user"], asked["user"]
    cell = body["fields"]["lines"]["rows"][0]["cells"]["date"]
    assert (cell["status"], cell["extractedValue"]) == ("judged", "02.01.2026"), cell


async def test_9_reader_2_and_the_judge_see_upright_pages_and_a_rotated_pages_box_lands_on_its_word(
    make: Make,
) -> None:
    need("tesseract")
    say = leaf("Statement page one", "1. The quarterly statement")
    models = Models(
        {1: "1. The quarterly statement"},
        extract={"rate": say},
        extract_second={"rate": leaf("x", "1. The quarterly statement")},
        extract_judge={"rate": say},
    )
    s = service(make, models)
    fid = await s.stored(scan_pdf(sideways_page=1), name="fax.pdf", mime=PDF)
    await extract(s, fid)
    for step in ("extract:second", "extract:judge"):
        w, h = size(models.seen(step)[0]["images"][0])
        # Drawn on its side, the page upright is wider than tall (as the vision reader gets it).
        assert w > h, (step, w, h)
    turned = Models({1: "Closing balance 1,204.55"}, extract={"rate": leaf("1,204.55", "Closing balance 1,204.55")})
    t = make(turned, None)
    t.extractor.page_image_policy = Allow()
    fid = await t.stored(text_pdf([["Closing balance 1,204.55"]], rotate=90), name="turned.pdf", mime=PDF)
    body = await extract(t, fid)
    [box] = body["fields"]["rate"]["boxes"]
    # Drawn at the unturned page's top left; turned 90 degrees it is the drawn page's top right.
    assert box["x"] > 0.5 and box["y"] < 0.5, box


async def test_10_a_disagreed_cell_the_judge_cannot_settle_makes_the_verdict_review(make: Make) -> None:
    first, second = statement("85.00"), statement("85.00")
    second["lines"]["rows"][1]["cells"]["amount"] = "-6.00"
    models = Models(extract=first, extract_second=second, extract_judge={"lines": {"rows": []}})
    s = service(make, models)
    fid = await s.stored(STATEMENT_TEXT.encode(), name="statement.txt")
    async with s.client as c:
        body = await read(c, fid, documentTypeId=await typed(c, STATEMENT))
    assert body["outcome"] == "review", body
    assert "lines[1].amount" in body["needsReview"], body["needsReview"]
    assert body["summary"]["counts"]["disagreed"] == 1, body["summary"]


async def test_11_a_flat_read_keeps_its_shape_and_an_absent_optional_field_stays_ok(make: Make) -> None:
    flat = [{"key": "invoice", "type": "text", "required": True}, {"key": "po", "type": "text"}]
    said = {"invoice": leaf("INV-77", "Invoice INV-77"), "po": leaf(None, None)}  # type: ignore[arg-type]
    models = Models(extract=said, extract_second=said)
    s = service(make, models)
    fid = await s.stored(b"Invoice INV-77", name="invoice.txt")
    body = await extract(s, fid, flat)
    assert (body["outcome"], body["needsReview"]) == ("ok", []), body
    assert body["fields"]["po"]["status"] == "not_on_page", body["fields"]["po"]
    invoice = body["fields"]["invoice"]
    assert {"value", "extractedValue", "confidence", "needsReview", "citation"} <= set(invoice), invoice
    assert invoice["value"] == "INV-77" and "rows" not in invoice


async def test_11b_an_empty_field_goes_to_a_person_when_a_page_could_not_be_read(make: Make) -> None:
    need("tesseract")
    out = io.BytesIO()
    c = Canvas(out, pagesize=LETTER)
    c.drawString(72, 700, "Invoice INV-77")
    c.showPage()
    # A scanned page: a picture and no text.
    c.drawImage(ImageReader(Image.new("L", (600, 800), 255)), 0, 0, *LETTER)  # pyright: ignore[reportUnknownMemberType]
    c.save()
    fields = [{"key": "invoice", "type": "text"}, {"key": "po", "type": "text"}]
    said = {"invoice": leaf("INV-77", "Invoice INV-77"), "po": leaf(None, None)}  # type: ignore[arg-type]
    s = service(make, Models(extract=said, extract_second=said))
    s.extractor.page_image_policy = None
    fid = await s.stored(out.getvalue(), name="invoice.pdf", mime=PDF)
    async with s.client as c:
        looked = await read(c, fid, fields=fields, pageImages=False)
        body = await read(c, fid, fields=fields, pageImages=False, ocr=False)
        r = await c.patch(
            f"/v1/documents/extractions/{body['id']}/fields/invoice",
            json={"value": "INV-78", "revision": body["revision"]},
            headers=OPS,
        )
    assert r.status_code == 200, r.text
    assert (looked["outcome"], looked["fields"]["po"]["status"]) == ("ok", "not_on_page"), "OCR found the page blank"
    assert (body["outcome"], body["needsReview"]) == ("review", ["po"]), body
    po = body["fields"]["po"]
    assert (po["status"], po["reason"]) == ("page_unread", "Page 2 could not be read"), po
    after = r.json()["data"]
    assert (after["needsReview"], after["fields"]["po"]["status"]) == (["po"], "page_unread"), after


async def test_12_the_tier_is_the_calls_then_the_types_then_the_teams_then_what_page_images_allow(
    make: Make,
) -> None:
    need("tesseract")
    models = Models({1: "Rate 3.9%"}, extract={"rate": leaf("3.9%", "Rate 3.9%")})
    s = make(models, None, second_opinion=False)
    s.extractor.page_image_policy = Allow()
    cast(Any, s.extractor).reading_tier_policy = TeamTier("fast")
    fid = await s.stored(scan_pdf(), name="rate.pdf", mime=PDF)
    rate = [{"key": "rate", "type": "text"}]
    async with s.client as c:

        async def tier(**body: Any) -> dict[str, Any]:
            r = await c.post("/v1/documents/extractions", json={"fileId": fid, **body}, headers=OPS)
            assert r.status_code == 200, r.text
            return r.json()["data"]["readingTier"]

        async def version(**body: Any) -> str | None:
            r = await c.post("/v1/document-types/rate/versions", json=body, headers=OPS)
            assert r.status_code == 201, r.text
            return r.json()["data"]["readingTier"]

        async def team_default() -> str:
            return (await c.get("/v1/documents/reading-cost", headers=OPS)).json()["data"]["teamDefault"]

        team = await tier(fields=rate)
        called = await tier(fields=rate, readingTier="accurate")
        r = await c.post(
            "/v1/document-types",
            json={"id": "rate", "name": "Rate", "fields": rate, "readingTier": "accurate"},
            headers=OPS,
        )
        assert r.status_code == 201, r.text
        by_type = await tier(documentTypeId="rate")
        called_fast = await tier(documentTypeId="rate", readingTier="fast")
        kept = await version(fields=rate)
        cleared = await version(fields=rate, readingTier=None)
        by_team = await tier(documentTypeId="rate")
        default = await team_default()
        await version(fields=rate, readingTier="accurate")
        cast(Any, s.extractor).reading_tier_policy = TeamTier(None)
        allowed = await tier(fields=rate)
        assert await team_default() == "accurate", "a team that chose none reads as its page images allow"
        s.extractor.page_image_policy = Deny()
        # A type's or team's Accurate where page images are not allowed reads Fast and says why.
        fell = await tier(documentTypeId="rate")
    assert (team["asked"], team["used"]) == ("fast", "fast"), team
    assert called["used"] == "accurate" and by_type["used"] == "accurate", (called, by_type)
    assert called_fast["used"] == "fast", called_fast
    # A version that says nothing keeps the last one's tier; null goes back to the team's.
    assert (kept, cleared, by_team["used"], default) == ("accurate", None, "fast", "fast"), by_team
    assert allowed["used"] == "accurate", allowed
    assert (fell["asked"], fell["used"]) == ("accurate", "fast") and fell["reason"], fell
    # Who read each page: the vision model on accurate, the text layer or OCR on fast.
    assert called["pages"] == [{"page": 1, "reader": "model"}], called
    assert [p["reader"] for p in fell["pages"]] in (["text"], ["ocr"]), fell


async def test_12e_a_team_tier_that_cannot_be_read_reads_fast(make: Make) -> None:
    """A team that chose fast must not be billed for vision reads while platform-service is out of reach, so a
    readingTier policy read that fails counts as fast, as a failed pageImages read counts as off."""

    class Unreachable:
        async def get(self, path: str) -> Any:
            raise ServiceUnreachable("platform-service did not answer")

    def unreachable(tenant: str, team: str) -> Unreachable:
        return Unreachable()

    models = Models({1: "Rate 3.9%"}, extract={"rate": leaf("3.9%", "Rate 3.9%")})
    s = make(models, None, second_opinion=False)
    s.extractor.page_image_policy = Allow()
    cast(Any, s.extractor).reading_tier_policy = PlatformPageImages(cast(Any, unreachable))
    fid = await s.stored(b"Rate 3.9%", name="rate.txt")
    async with s.client as c:
        r = await c.post("/v1/documents/extractions", json={"fileId": fid, "fields": [{"key": "rate"}]}, headers=OPS)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["readingTier"]["used"] == "fast", r.json()["data"]["readingTier"]


async def test_12b_a_call_naming_accurate_where_page_images_are_off_is_refused(make: Make) -> None:
    models = Models({1: "Rate 3.9%"}, extract={"rate": leaf("3.9%", "Rate 3.9%")})
    s = make(models, None, second_opinion=False)
    s.extractor.page_image_policy = Deny()
    fid = await s.stored(b"Rate 3.9%", name="rate.txt")
    async with s.client as c:
        r = await c.post(
            "/v1/documents/extractions",
            json={"fileId": fid, "fields": [{"key": "rate", "type": "text"}], "readingTier": "accurate"},
            headers=OPS,
        )
    # A team setting, not the caller's role: no role would let this call run.
    assert (r.status_code, r.json()["error"]["code"]) == (400, "validation_failed"), r.text
    assert models.calls == [], models.calls


async def test_12b2_a_call_naming_accurate_while_the_policy_cannot_be_read_is_503(make: Make) -> None:
    # platform-service down says nothing about the team's setting; a 400 would tell the caller to change its request.
    class Unreachable:
        async def get(self, path: str) -> Any:
            raise ServiceUnreachable("platform-service did not answer")

    models = Models({1: "Rate 3.9%"}, extract={"rate": leaf("3.9%", "Rate 3.9%")})
    s = make(models, None, second_opinion=False)
    s.extractor.page_image_policy = PlatformPageImages(lambda tenant, team: cast(Any, Unreachable()))
    fid = await s.stored(b"Rate 3.9%", name="rate.txt")
    async with s.client as c:
        r = await c.post(
            "/v1/documents/extractions",
            json={"fileId": fid, "fields": [{"key": "rate", "type": "text"}], "readingTier": "accurate"},
            headers=OPS,
        )
    assert (r.status_code, r.json()["error"]["code"]) == (503, "policy_unread"), r.text
    assert models.calls == [], models.calls


async def test_12c_the_reading_serves_the_kept_markdown_and_its_tier_without_a_model_call(make: Make) -> None:
    need("tesseract")
    models = Models({1: "Rate **3.9%**"}, extract={"rate": leaf("3.9%", "Rate 3.9%")})
    s = make(models, None, second_opinion=False)
    s.extractor.page_image_policy = Allow()
    fid = await s.stored(scan_pdf(), name="rate.pdf", mime=PDF)
    async with s.client as c:
        before = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
        r = await c.post(
            "/v1/documents/extractions",
            json={"fileId": fid, "fields": [{"key": "rate", "type": "text"}], "readingTier": "accurate"},
            headers=OPS,
        )
        assert r.status_code == 200, r.text
        calls = len(models.calls)
        got = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    shown: list[dict[str, Any]] = before.get("pages") or []
    assert "readingTier" not in before and all("markdown" not in p for p in shown), before
    assert got["readingTier"] == {"used": "accurate", "pages": [{"page": 1, "reader": "model"}]}, got["readingTier"]
    assert got["pages"][0]["markdown"] == "Rate **3.9%**", got["pages"][0]
    assert len(models.calls) == calls, models.calls[calls:]


async def test_13_a_scan_read_with_defaults_gets_word_boxes_and_one_with_no_words_is_page_only(make: Make) -> None:
    need("tesseract")
    quote = "**1. The quarterly** statement"
    models = Models({1: quote}, extract={"rate": leaf("quarterly", quote)})
    s = make(models, None)
    s.extractor.page_image_policy = Allow()
    # Rasterised: scan_pdf alone keeps a text layer, so the read with OCR off would still have words.
    fid = await s.stored(scan(scan_pdf()), name="scan.pdf", mime=PDF)
    async with s.client as c:
        rate = [{"key": "rate", "type": "text"}]
        boxed = (await c.post("/v1/documents/extractions", json={"fileId": fid, "fields": rate}, headers=OPS)).json()
        bare = await c.post(
            "/v1/documents/extractions", json={"fileId": fid, "fields": rate, "ocr": False}, headers=OPS
        )
    field = boxed["data"]["fields"]["rate"]
    assert field["located"] == "box" and field["boxes"], field
    unboxed = bare.json()["data"]["fields"]["rate"]
    assert unboxed["located"] == "page" and not unboxed.get("boxes"), unboxed


async def test_14_row_edits_keep_the_original_recheck_and_refuse_a_stale_revision(make: Make) -> None:
    models = Models(INVOICE_MD, extract=INVOICE_READ, extract_second=INVOICE_READ)
    s = service(make, models)
    fid = await s.stored("\n".join(INVOICE_PAGES[0] + INVOICE_PAGES[1]).encode(), name="invoice.txt")
    check = {"id": "lines_add_up", "kind": "rows_sum", "rows": "line_items[*].amount", "equals": "total"}
    async with s.client as c:
        read_ = await read(c, fid, documentTypeId=await typed(c, INVOICE, checks=[check]))
        eid, rev = read_["id"], read_["revision"]
        base = f"/v1/documents/extractions/{eid}"
        set_ = await c.patch(
            f"{base}/fields/line_items",
            json={"path": "line_items[0].amount", "value": "5.50", "revision": rev},
            headers=OPS,
        )
        assert set_.status_code == 200, set_.text
        after = set_.json()["data"]
        assert after["summary"]["checksFailed"] == ["lines_add_up"], after["summary"]
        rev = after["revision"]
        added = await c.post(
            f"{base}/rows",
            json={
                "list": "line_items",
                "index": 4,
                "revision": rev,
                "cells": {"description": "Fee", "amount": "-1.00"},
            },
            headers=OPS,
        )
        again = await c.post(
            f"{base}/rows",
            json={
                "list": "line_items",
                "index": 4,
                "revision": rev,
                "cells": {"description": "Fee", "amount": "-1.00"},
            },
            headers=OPS,
        )
        assert (added.status_code, again.status_code) == (200, 409), (added.text, again.text)
        rev = added.json()["data"]["revision"]
        confirmed = await c.post(f"{base}/confirm", json={"paths": ["invoice"], "revision": rev}, headers=OPS)
        assert confirmed.status_code == 200, confirmed.text
        stale = await c.post(
            f"{base}/rows/remove", json={"list": "line_items", "index": 1, "revision": rev}, headers=OPS
        )
        theirs = await c.post(
            f"{base}/confirm", json={"paths": ["invoice"], "revision": rev + 1}, headers={"X-Team-Id": "team_cards"}
        )
        final = (await c.get(base, headers=OPS)).json()["data"]
    assert stale.status_code == 409 and theirs.status_code == 404, (stale.text, theirs.text)
    assert len(final["fields"]["line_items"]["rows"]) == 5, final["fields"]["line_items"]
    assert final["summary"]["checksFailed"] == [], final["summary"]
    actions = [(x["field"], x["action"]) for x in final["corrections"]]
    assert actions == [("line_items[0].amount", "set"), ("line_items[4]", "add_row"), ("invoice", "confirm")], actions
    assert final["corrections"][0]["original"] == 4.5, final["corrections"][0]


async def test_14b_a_role_or_token_without_documents_edit_corrects_nothing(make: Make) -> None:
    """Every built-in role holds documents.edit, so a custom role with view and run only, and a service token holding
    documents:view only, are the callers the four correction routes must refuse, writing nothing."""
    models = Models(INVOICE_MD, extract=INVOICE_READ, extract_second=INVOICE_READ)
    s = service(make, models)
    fid = await s.stored("\n".join(INVOICE_PAGES[0] + INVOICE_PAGES[1]).encode(), name="invoice.txt")
    view_only = service_token(
        dev_service_signer(), service="agents", audience="documents", tenant_id=s.tenant, scopes=["documents:view"],
        team_id="team_ops",
    )  # fmt: skip
    async with s.client as c:
        read_ = await read(c, fid, documentTypeId=await typed(c, INVOICE))
        eid, rev = read_["id"], read_["revision"]
        base = f"/v1/documents/extractions/{eid}"
        cell = {"path": "line_items[0].amount", "value": "5.50", "revision": rev}
        row = {"list": "line_items", "index": 4, "revision": rev, "cells": {"description": "Fee"}}
        calls = [
            ("PATCH", f"{base}/fields/line_items", cell),
            ("POST", f"{base}/confirm", {"paths": ["invoice"], "revision": rev}),
            ("POST", f"{base}/rows", row),
            ("POST", f"{base}/rows/remove", {"list": "line_items", "index": 1, "revision": rev}),
        ]
        checker = "role_checker"
        as_checker(s.app, s.tenant, checker, encode_grid([("documents", "view", "all"), ("documents", "run", "all")]))
        person = [await c.request(m, u, json=b, headers=OPS) for m, u, b in calls]
        bearer = {"Authorization": f"Bearer {view_only}"}
        token = [await c.request(m, u, json=b, headers=bearer) for m, u, b in calls]
        final = (await c.get(base, headers=OPS)).json()["data"]
    assert [(r.status_code, code(r)) for r in person] == [(403, "role_required")] * 4, person[0].text
    assert [r.status_code for r in token] == [403] * 4, token[0].text
    assert (final["revision"], final["corrections"]) == (rev, []), final


def code(r: httpx.Response) -> str | None:
    """The error code of a refused call; None for one that went through."""
    body: dict[str, Any] = r.json()
    error: dict[str, Any] = body.get("error") or {}
    return error.get("code")


def as_checker(app: Any, tenant: str, role: str, grid: dict[str, str]) -> None:
    """The person signed in from now on holds only `role` in team_ops, a custom role with `grid`."""

    async def person(request: Request, authorization: Annotated[str | None, Header()] = None) -> Principal:
        if authorization:
            return await current_caller(request, authorization=authorization)
        p = Principal(
            kind="person", sub="usr_checker", email="a.osei@harborpine.example", name="a.osei", tenant_id=tenant,
            team_id="team_ops", team_ids=["team_ops"], roles={"team_ops": role}, scopes=[], auth_method="session",
            access={"team_ops": [role]}, grids={role: grid}, security_team="team_security",
        )  # fmt: skip
        isolation.enter_caller(p, dev=False)
        return p

    app.dependency_overrides[current_caller] = person


async def test_14c_an_answer_stored_before_statuses_and_summaries_is_corrected(make: Make, engine: AsyncEngine) -> None:
    """Reads kept before this release have no per-field status, no summary and no reading tier; a person still
    corrects one as an older caller does, without a revision, and gets the summary worked out."""
    models = Models(INVOICE_MD, extract=INVOICE_READ, extract_second=INVOICE_READ)
    s = service(make, models)
    fid = await s.stored("\n".join(INVOICE_PAGES[0] + INVOICE_PAGES[1]).encode(), name="invoice.txt")
    async with s.client as c:
        eid = (await read(c, fid, documentTypeId=await typed(c, INVOICE)))["id"]
        x = extractions.c
        with isolation.tenant_wide("test: an answer as an older release kept it", tenant_id=s.tenant):
            async with isolation.isolated_tx(engine) as conn:
                kept: dict[str, Any] = json.loads(
                    (await conn.execute(sa.select(x.result).where(x.id == eid))).scalar_one()
                )
                for name in ("summary", "readingTier", "reads"):
                    kept.pop(name, None)
                fields: dict[str, dict[str, Any]] = kept["fields"]
                for f in fields.values():
                    rows: list[dict[str, Any]] = f.get("rows") or []
                    cells: list[dict[str, Any]] = [c for row in rows for c in row["cells"].values()]
                    for leaf_ in [f, *cells]:
                        leaf_.pop("status", None)
                        leaf_.pop("located", None)
                await conn.execute(sa.update(extractions).where(x.id == eid).values(result=json.dumps(kept)))
        base = f"/v1/documents/extractions/{eid}"
        r = await c.patch(f"{base}/fields/total", json={"value": 13.5}, headers=OPS)
        final = (await c.get(base, headers=OPS)).json()["data"]
    assert r.status_code == 200, r.text
    assert final["fields"]["total"]["value"] == 13.5 and final["fields"]["total"]["status"] == "corrected", final
    assert final["summary"]["counts"]["corrected"] == 1, final["summary"]


async def test_15_struck_text_on_the_court_order_is_never_read_as_current(make: Make) -> None:
    need("tesseract")
    title = "ORDER GRANTING PLAINTIFF'S MOTION TO COMPEL DISCOVERY"
    quote = "ORDER ~~DENYING~~ GRANTING PLAINTIFF'S MOTION TO COMPEL DISCOVERY"
    said = {"title": leaf("ORDER DENYING GRANTING PLAINTIFF'S MOTION TO COMPEL DISCOVERY", quote)}
    models = Models({1: f"# {quote}\nCase No. ~~ZZ-CV-2026-1295~~ ZZ-CV-2026-6587"}, extract=said, extract_second=said)
    s = service(make, models)
    fid = await s.stored(look_alike("court_order").data, name="order.pdf", mime=PDF)
    body = await extract(s, fid, [{"key": "title", "type": "text", "required": True}])
    assert body["fields"]["title"]["value"] == title, body["fields"]["title"]


async def test_12d_the_cost_per_tier_is_a_per_page_estimate(make: Make) -> None:
    s = make(Models(), None)
    async with s.client as c:
        r = await c.get("/v1/documents/reading-cost", headers=OPS)
    assert r.status_code == 200, r.text
    tiers = {t["tier"]: t for t in r.json()["data"]["tiers"]}
    assert set(tiers) == {"fast", "accurate"}, tiers
    assert all(t["label"] == "Estimate" and float(t["perPage"]) > 0 for t in tiers.values()), tiers
    assert float(tiers["accurate"]["perPage"]) > float(tiers["fast"]["perPage"]), tiers
    assert not any("token" in k.lower() for t in tiers.values() for k in t), tiers


def image_pdf(pages: int) -> bytes:
    """A PDF of picture pages only, with no text layer, as a scanner gives it."""
    shots = [Image.new("L", (850, 1100), 255) for _ in range(pages)]
    buf = io.BytesIO()
    shots[0].save(buf, "PDF", save_all=True, append_images=shots[1:], resolution=100)
    return buf.getvalue()


MARK = [{"key": "mark", "type": "text", "required": True}]


async def test_16_a_file_longer_than_the_vision_cap_reads_every_page_on_either_tier(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The vision model transcribes the first 50 pages; the rest keep their text layer, so no page is left out.
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10**9)  # read inline, not queued
    monkeypatch.setattr(extraction, "SYNC_PAGES", 100)
    models = Models(extract={"mark": leaf("MARK052", "MARK052", 52)})
    s = service(make, models)
    fid = await s.stored(text_pdf([[f"MARK{n:03d}"] for n in range(1, 53)]), name="statement.pdf", mime=PDF)
    async with s.client as c:
        accurate = await read(c, fid, fields=MARK)
        fast = await read(c, fid, fields=MARK, readingTier="fast")
    assert sorted(c["images"][0].page for c in models.seen("read:markdown")) == list(range(1, 51))
    for body, prompt in ((accurate, models.seen("extract")[0]["user"]), (fast, models.seen("extract")[-1]["user"])):
        assert "MARK051" in prompt and "MARK052" in prompt, prompt[-300:]
        assert len(body["readingTier"]["pages"]) == 52, body["readingTier"]


async def test_16b_a_vision_page_cut_off_is_named_and_one_with_no_text_to_stand_in_fails_the_read(make: Make) -> None:
    models = Models({1: "Statement page one"}, extract={"mark": leaf("MARK002", "MARK002", 2)})
    models.cut = {2}
    s = service(make, models)
    with_text = await s.stored(text_pdf([["MARK001"], ["MARK002"]]), name="two.pdf", mime=PDF)
    pictures = await s.stored(image_pdf(2), name="scan.pdf", mime=PDF)
    async with s.client as c:
        body = await read(c, with_text, fields=MARK)
        lost = await read(c, pictures, fields=MARK, ocr=False)
    assert body["status"] == "done", body
    assert body["readingTier"]["pages"][1] == {"page": 2, "reader": "text", "missed": "reply_cut_off"}, body
    assert (lost["status"], lost["error"]["code"]) == ("failed", "reply_cut_off"), lost
    assert "Page 2" in lost["error"]["message"] and not lost.get("fields"), lost


async def test_16c_a_type_saved_with_more_fields_than_the_cap_still_reads(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Types were saved with no field cap before it came in; reading one must never be refused for it.
    wide = [{"key": f"f{n}", "type": "text"} for n in range(160)]
    s = make(Models(), None)
    async with s.client as c:
        with monkeypatch.context() as m:
            m.setattr(shapes, "MAX_LEAVES", 1000)
            await typed(c, wide)
        fid = await s.stored(b"Invoice INV-77", name="invoice.txt")
        r = await c.post("/v1/documents/extractions", json={"fileId": fid, "documentTypeId": "invoice"}, headers=OPS)
    assert r.status_code == 200, r.text


async def test_16d_a_picture_file_past_the_vision_cap_with_ocr_off_fails_and_keeps_nothing(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pages 51 and 52 have no text layer and no OCR: read as done, their fields would pass as not found.
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10**9)
    monkeypatch.setattr(extraction, "SYNC_PAGES", 100)
    models = Models(extract={"mark": leaf("MARK001", "page 1")})
    s = service(make, models)
    fid = await s.stored(image_pdf(52), name="scan.pdf", mime=PDF)
    async with s.client as c:
        first = await read(c, fid, fields=MARK, ocr=False)
        again = await read(c, fid, fields=MARK, ocr=False)
    for body in (first, again):
        assert (body["status"], body["error"]["code"]) == ("failed", "page_limit"), body
        assert "Pages 51, 52" in body["error"]["message"] and not body.get("fields"), body
    assert len(models.seen("read:markdown")) == 100, "the first read's Markdown was kept as if it held every page"


@pytest.mark.parametrize(
    ("raised", "answer"),
    [
        (ReadingError("unsupported_format", "page 1 cannot be drawn"), (200, "unreadable")),
        (FileMissingError("the file was deleted"), (404, None)),
    ],
)
async def test_16e_a_page_that_cannot_be_drawn_keeps_its_answer_and_stops_the_other_pages(
    make: Make, monkeypatch: pytest.MonkeyPatch, raised: Exception, answer: tuple[int, str | None]
) -> None:
    # The vision pages run at once; one page's error must reach the caller as itself, not wrapped with the others'.
    monkeypatch.setattr(extraction, "SYNC_BYTES", 10**9)
    drawn: list[int] = []

    def render(data: bytes, mime: str, pages: list[int]) -> Any:
        drawn.extend(pages)
        raise raised

    monkeypatch.setattr(extraction.page_images, "render", render)
    models = Models(extract={"mark": leaf("MARK001", "page 1")})
    s = service(make, models)
    fid = await s.stored(image_pdf(4), name="scan.pdf", mime=PDF)
    async with s.client as c:
        r = await c.post(
            "/v1/documents/extractions",
            json={"fileId": fid, "fields": MARK, "ocr": False, "pageImages": True},
            headers=OPS,
        )
        await asyncio.sleep(0.05)
    got = (r.status_code, r.json().get("data", {}).get("status") if r.status_code == 200 else None)
    assert got == answer, r.text
    # A page already drawing may finish; the other pages are never drawn and no page reaches the model.
    assert len(drawn) < 4 and models.seen("read:markdown") == [], (drawn, models.seen("read:markdown"))


async def test_17_a_list_reply_with_a_blank_key_or_its_cells_in_a_one_item_list_is_read(make: Make) -> None:
    """Two slips a model makes in list rows (measured on the structured set): a stray blank key beside quote, page
    and cells, and a row's cells wrapped in a one-item list. Both still give every cell, so the read keeps the rows
    instead of failing the whole document as schema_error."""
    slipped: dict[str, Any] = {
        "invoice": leaf("INV-77", "Invoice INV-77"),
        "line_items": {
            "rows": [
                {**row("Bolts 4.50", 1, description="Bolts", amount="4.50"), " ": ""},
                {"quote": "Nuts 4.50", "page": 1, "cells": [{"description": "Nuts", "amount": "4.50"}]},
            ]
        },
        "total": leaf("9.00", "Total 9.00"),
    }
    models = Models(extract=slipped, extract_second=slipped)
    s = service(make, models)
    fid = await s.stored(b"Invoice INV-77\nBolts 4.50\nNuts 4.50\nTotal 9.00", name="invoice.txt")
    body = await extract(s, fid, INVOICE)
    assert body["status"] == "done", body.get("error")
    assert [r["description"] for r in body["fields"]["line_items"]["value"]] == ["Bolts", "Nuts"], body["fields"]


async def test_18_every_reader_and_the_judge_are_told_a_value_leaves_out_its_printed_label(make: Make) -> None:
    """Reader 2 and the judge kept printed labels with values ("Tel (555) 0149-9650", "Receipt ZZ-RC-3180179") on
    every receipt of the structured set while reader 1 did not; the rule must reach all three."""
    models = Models(
        extract={"invoice": leaf("INV-77", "Invoice INV-77")},
        extract_second={"invoice": leaf("Invoice INV-77", "Invoice INV-77")},
        extract_judge={"invoice": leaf("INV-77", "Invoice INV-77")},
    )
    s = service(make, models)
    fid = await s.stored(b"Invoice INV-77", name="invoice.txt")
    body = await extract(s, fid, INVOICE[:1])
    assert body["fields"]["invoice"]["value"] == "INV-77", body["fields"]
    for step in ("extract", "extract:second", "extract:judge"):
        [call] = models.seen(step)
        assert "without its printed label" in call["system"], (step, call["system"])
