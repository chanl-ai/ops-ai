"""What a person in a team that masks personal data (the aiStepsMaskPersonalData policy) reads from the reading and
layout routes, by failure mode: a reading's and a layout's text, blocks, lines, cells, words and form field values are
masked, whole or one page, a value across the end of a run of words too, and a service token reads them as stored. An
API key holds no documents grant, so it reaches none of these routes.

The values are masked as extracted fields are, by ops_pii: a pattern (an SSN, a long account number) and a value its
label names as personal data (a lettered account id after "Account id", a tax id after "Tax ID", the same in a table
row or under a form field's name). ops_pii does not mask a person's name, so each sample holds one and no test asserts
on it. A word is one value with no label beside it ("BUS-7781"), so it is masked only by the text around it.

Two samples, both text-layer PDFs read with no OCR and no model: a clinic letter with a table and fillable form fields,
and a two-page freight invoice with a table. The team's policy is faked as test_masked_reads.py fakes it.

Last, the names a reading carries around the text of a page, which are the file's own words too: a spreadsheet's sheet
names, on a table and in the warning that a long sheet was cut short, a fillable form's field names, and the title and
author the file's properties hold."""

from __future__ import annotations

import io
import time
from dataclasses import dataclass
from typing import Any, cast

import httpx
import openpyxl
import pytest
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas

from ops_documents import masking
from ops_extract.shapes import Layout, LayoutWord
from ops_identity import dev_service_signer
from ops_identity.testing import service_token
from ops_ingest.parsers import spreadsheet

from .conftest import OPS, Make, Service
from .test_masked_reads import Masking
from .test_vision_reader import PDF, XLSX

READINGS = "/v1/documents/readings"
LAYOUT = "/v1/documents/layout"
# Where a reading and a layout carry what was read from the page.
READING_PLACES = {
    "pages.text",
    "pages.blocks.text",
    "pages.blocks.lines.text",
    "pages.blocks.cells.text",
    "pages.words.text",
    "pages.formFields.value",
}
LAYOUT_PLACES = {"blocks.text", "blocks.cells.text", "words.text"}


@dataclass(frozen=True)
class Sample:
    """A file with the values a masking team must not read in it, and words that are not personal data."""

    name: str
    body: bytes
    real: tuple[str, ...]
    kept: tuple[str, ...]


def _table(c: Canvas, top: float, rows: list[tuple[str, str]]) -> None:
    """A ruled table of label and value rows, so the reader finds its cells."""
    left, widths, height = 72, (150, 200), 22
    for i in range(len(rows) + 1):
        c.line(left, top - i * height, left + sum(widths), top - i * height)
    for x in (left, left + widths[0], left + sum(widths)):
        c.line(x, top, x, top - len(rows) * height)
    for i, row in enumerate(rows):
        for x, cell in zip((left, left + widths[0]), row, strict=True):
            c.drawString(x + 6, top - i * height - 15, cell)


def _pdf(pages: list[tuple[list[str], list[tuple[str, str]], dict[str, str]]]) -> bytes:
    """A text-layer PDF: per page its printed lines, a table's rows and the values typed into its form fields."""
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=LETTER, invariant=1)
    for lines, rows, fields in pages:
        c.setFont("Helvetica", 12)
        y = 720
        for line in lines:
            c.drawString(72, y, line)
            y -= 24
        if rows:
            _table(c, y - 10, rows)
        y -= 50 + 22 * len(rows)
        for name, value in fields.items():
            c.acroForm.textfield(name=name, value=value, x=72, y=y, width=200, height=18, fontSize=10)  # pyright: ignore[reportUnknownMemberType]
            y -= 30
        c.showPage()
    c.save()
    return buf.getvalue()


# A lettered account id only its label marks as personal data, a tax id only its label marks, and an SSN.
PATIENT_ACCOUNT, CLINIC_TAX_ID, PATIENT_SSN = "PAT-5521", "12-3456789", "123-45-6789"
CLINIC_LETTER = Sample(
    "clinic-letter.pdf",
    _pdf(
        [
            (
                [
                    "Harbor Pine Family Clinic",
                    "Patient Maria Okafor",
                    f"Account id {PATIENT_ACCOUNT}",
                    f"Tax ID: {CLINIC_TAX_ID}",
                    f"Patient SSN {PATIENT_SSN}",
                    "Your follow-up visit is booked for 14 March.",
                ],
                [("Account no", PATIENT_ACCOUNT), ("Tax ID", CLINIC_TAX_ID), ("Visit", "Follow-up")],
                {"tax_id": CLINIC_TAX_ID, "account_id": PATIENT_ACCOUNT},
            )
        ]
    ),
    real=(PATIENT_ACCOUNT, CLINIC_TAX_ID, PATIENT_SSN),
    kept=("Harbor Pine Family Clinic", "Your follow-up visit is booked for 14 March.", "Follow-up"),
)
# The same kinds on an invoice, and a bank account number on its second page.
SHIPPER_ACCOUNT, CARRIER_TAX_ID, BANK_ACCOUNT = "BUS-7781", "98-7654321", "004417820931"
FREIGHT_INVOICE = Sample(
    "freight-invoice.pdf",
    _pdf(
        [
            (
                [
                    "Bluewater Freight Lines",
                    "Invoice INV-30188",
                    "Bill to Daniel Reyes",
                    f"Account id {SHIPPER_ACCOUNT}",
                    f"Tax ID: {CARRIER_TAX_ID}",
                    "Two pallets, Rotterdam to Leeds.",
                ],
                [("Account no", SHIPPER_ACCOUNT), ("Tax ID", CARRIER_TAX_ID), ("Pallets", "2")],
                {},
            ),
            (
                [
                    "Remittance advice",
                    f"Pay to account {BANK_ACCOUNT}",
                    f"Carrier Tax ID: {CARRIER_TAX_ID}",
                    "Payment is due within 30 days.",
                ],
                [],
                {},
            ),
        ]
    ),
    real=(SHIPPER_ACCOUNT, CARRIER_TAX_ID, BANK_ACCOUNT),
    # An invoice's own number is a record number, which is never masked.
    kept=("Bluewater Freight Lines", "INV-30188", "Two pallets, Rotterdam to Leeds.", "Payment is due within 30 days."),
)
SAMPLES = (CLINIC_LETTER, FREIGHT_INVOICE)


def places(node: object, value: str, at: str = "") -> set[str]:
    """Where in an answer `value` reads, as the names leading to it ("pages.words.text")."""
    if isinstance(node, str):
        return {at} if value in node else set()
    if isinstance(node, dict):
        inside = cast(dict[str, Any], node)
        return {p for k, v in inside.items() for p in places(v, value, f"{at}.{k}" if at else k)}
    if isinstance(node, list):
        return {p for v in cast(list[Any], node) for p in places(v, value, at)}
    return set()


def shown_in(answers: dict[str, httpx.Response], samples: dict[str, Sample]) -> list[str]:
    """Each answer that carries a real value of its sample: the route, the values and where they read."""
    found: list[str] = []
    for route, r in answers.items():
        values = [v for v in samples[route].real if v in r.text]
        if values:
            where = sorted({p for v in values for p in places(r.json()["data"], v)})
            found.append(f"{route} shows {values} in {where}")
    return found


def blanked_in(
    answers: dict[str, httpx.Response], samples: dict[str, Sample], *, page_one: str
) -> dict[str, list[str]]:
    """Each answer that lost words that are not personal data; a one-page answer is asked only for page 1's."""
    first_page = {CLINIC_LETTER.name: CLINIC_LETTER.kept, FREIGHT_INVOICE.name: FREIGHT_INVOICE.kept[:3]}
    lost: dict[str, list[str]] = {}
    for route, r in answers.items():
        sample = samples[route]
        kept = first_page[sample.name] if page_one in route else sample.kept
        if gone := [k for k in kept if k not in r.text]:
            lost[route] = gone
    return lost


def parts(node: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """A list an answer carries under `key`, empty when it is left out."""
    found: list[dict[str, Any]] = node.get(key) or []
    return found


def reading_frame(reading: dict[str, Any], page: int | None = None) -> dict[str, Any]:
    """What identifies a reading and places its parts on the page: masking changes none of it, nor how many parts."""
    return {
        **{k: reading.get(k) for k in ("fileId", "digest", "status", "readerVersion", "pagesTotal", "pagesDone")},
        "pages": [
            {
                **{k: p.get(k) for k in ("number", "source", "width", "height")},
                "blocks": [
                    {
                        **{k: b.get(k) for k in ("id", "kind", "order", "box")},
                        "lines": [line.get("box") for line in parts(b, "lines")],
                        "cells": [{k: c.get(k) for k in ("id", "row", "col", "box")} for c in parts(b, "cells")],
                    }
                    for b in parts(p, "blocks")
                ],
                "words": [(w.get("box"), w.get("confidence")) for w in parts(p, "words")],
                "formFields": [{k: f.get(k) for k in ("name", "kind", "page", "box")} for f in parts(p, "formFields")],
            }
            for p in parts(reading, "pages")
            if page is None or p.get("number") == page
        ],
    }


def layout_frame(layout: dict[str, Any], page: int | None = None) -> dict[str, Any]:
    """What identifies a layout's parts and places them on the page: masking changes none of it, nor how many parts."""

    def on_page(rows: list[dict[str, Any]], number: str = "page") -> list[dict[str, Any]]:
        return [r for r in rows if page is None or r.get(number) == page]

    return {
        "engine": layout.get("engine"),
        "pages": on_page(parts(layout, "pages"), "number"),
        "blocks": [
            {
                **{k: b.get(k) for k in ("id", "page", "kind", "order", "box")},
                "cells": [{k: c.get(k) for k in ("id", "row", "col", "box")} for c in parts(b, "cells")],
            }
            for b in on_page(parts(layout, "blocks"))
        ],
        "words": [(w.get("page"), w.get("box"), w.get("conf")) for w in on_page(parts(layout, "words"))],
    }


def unanswered(answers: dict[str, httpx.Response]) -> dict[str, str]:
    return {route: r.text for route, r in answers.items() if r.status_code != 200}


async def test_a_person_in_a_masking_team_reads_no_real_value_in_a_readings_text_blocks_cells_or_words(
    make: Make,
) -> None:
    s = make()
    one = f"GET {READINGS}/{{fileId}}?page=1"
    masked: dict[str, httpx.Response] = {}
    shown: dict[str, httpx.Response] = {}
    of: dict[str, Sample] = {}
    async with s.client as c:
        for sample in SAMPLES:
            fid = await s.stored(sample.body, name=sample.name, mime=PDF)
            s.extractor.masking = Masking(True)
            asked = {
                f"POST {READINGS} (first read)": await c.post(READINGS, json={"fileId": fid}, headers=OPS),
                f"GET {READINGS}/{{fileId}}": await c.get(f"{READINGS}/{fid}", headers=OPS),
                one: await c.get(f"{READINGS}/{fid}", params={"page": 1}, headers=OPS),
                f"POST {READINGS} (stored)": await c.post(READINGS, json={"fileId": fid}, headers=OPS),
            }
            for route, r in asked.items():
                masked[f"{route} of {sample.name}"] = r
                of[f"{route} of {sample.name}"] = sample
            s.extractor.masking = Masking(False)
            shown[sample.name] = await c.get(f"{READINGS}/{fid}", headers=OPS)
    assert not unanswered({**masked, **shown}), unanswered({**masked, **shown})
    real = {name: r.json()["data"] for name, r in shown.items()}
    for sample in SAMPLES:
        unread = [v for v in sample.real if not {"pages.text", "pages.words.text"} <= places(real[sample.name], v)]
        assert not unread, f"{sample.name} is read with {unread} in its text and words when the team masks nothing"
    covered = {p for sample in SAMPLES for v in sample.real for p in places(real[sample.name], v)}
    assert covered >= READING_PLACES, f"no sample reads a real value in {sorted(READING_PLACES - covered)}"

    leaked = shown_in(masked, of)
    assert not leaked, "; ".join(leaked) + " to a team that masks personal data"

    lost = blanked_in(masked, of, page_one=one)
    assert not lost, f"masking takes personal data only; these answers lost other words: {lost}"
    for route, r in masked.items():
        page = 1 if route.startswith(one) else None
        expected = reading_frame(real[of[route].name], page)
        assert expected["pages"], f"{of[route].name} has the pages {route} asks for"
        assert reading_frame(r.json()["data"], page) == expected, (
            f"{route}: masking changes values, never an id, a status, a box or how many blocks, cells and words"
        )


async def test_a_person_in_a_masking_team_reads_no_real_value_from_either_layout_route(make: Make) -> None:
    s = make()
    one = f"GET {LAYOUT}/{{fileId}}?page=1"
    masked: dict[str, httpx.Response] = {}
    shown: dict[str, httpx.Response] = {}
    of: dict[str, Sample] = {}
    async with s.client as c:
        for sample in SAMPLES:
            fid = await s.stored(sample.body, name=sample.name, mime=PDF)
            s.extractor.masking = Masking(True)
            asked = {
                f"POST {LAYOUT} (first read)": await c.post(LAYOUT, json={"fileId": fid}, headers=OPS),
                f"GET {LAYOUT}/{{fileId}}": await c.get(f"{LAYOUT}/{fid}", headers=OPS),
                one: await c.get(f"{LAYOUT}/{fid}", params={"page": 1}, headers=OPS),
                f"POST {LAYOUT} (stored)": await c.post(LAYOUT, json={"fileId": fid}, headers=OPS),
            }
            for route, r in asked.items():
                masked[f"{route} of {sample.name}"] = r
                of[f"{route} of {sample.name}"] = sample
            s.extractor.masking = Masking(False)
            shown[sample.name] = await c.get(f"{LAYOUT}/{fid}", headers=OPS)
    assert not unanswered({**masked, **shown}), unanswered({**masked, **shown})
    real = {name: r.json()["data"] for name, r in shown.items()}
    for sample in SAMPLES:
        unread = [v for v in sample.real if not places(real[sample.name], v) >= {"blocks.text", "words.text"}]
        assert not unread, (
            f"{sample.name} is laid out with {unread} in its blocks and words when the team masks nothing"
        )
    covered = {p for sample in SAMPLES for v in sample.real for p in places(real[sample.name], v)}
    assert covered >= LAYOUT_PLACES, f"no sample lays out a real value in {sorted(LAYOUT_PLACES - covered)}"

    leaked = shown_in(masked, of)
    assert not leaked, "; ".join(leaked) + " to a team that masks personal data"

    lost = blanked_in(masked, of, page_one=one)
    assert not lost, f"masking takes personal data only; these answers lost other words: {lost}"
    for route, r in masked.items():
        page = 1 if route.startswith(one) else None
        expected = layout_frame(real[of[route].name], page)
        assert expected["blocks"] and expected["words"], f"{of[route].name} has the blocks and words {route} asks for"
        assert layout_frame(r.json()["data"], page) == expected, (
            f"{route}: masking changes values, never an id, a kind, a box or how many blocks, cells and words"
        )


async def test_a_service_token_reads_real_text_and_layout_though_the_team_masks(make: Make) -> None:
    s = make()
    s.extractor.masking = Masking(True)
    token = service_token(
        dev_service_signer(), service="agents", audience="documents", tenant_id=s.tenant,
        scopes=["documents:view", "documents:run"], team_id="team_ops",
    )  # fmt: skip
    step = {"Authorization": f"Bearer {token}"}
    answers: dict[str, httpx.Response] = {}
    of: dict[str, Sample] = {}
    async with s.client as c:
        for sample in SAMPLES:
            fid = await s.stored(sample.body, name=sample.name, mime=PDF)
            asked = {
                f"POST {READINGS}": await c.post(READINGS, json={"fileId": fid}, headers=step),
                f"GET {READINGS}/{{fileId}}": await c.get(f"{READINGS}/{fid}", headers=step),
                f"POST {LAYOUT}": await c.post(LAYOUT, json={"fileId": fid}, headers=step),
                f"GET {LAYOUT}/{{fileId}}": await c.get(f"{LAYOUT}/{fid}", headers=step),
            }
            for route, r in asked.items():
                answers[f"{route} of {sample.name}"] = r
                of[f"{route} of {sample.name}"] = sample
    assert not unanswered(answers), unanswered(answers)
    masked = {route: [v for v in of[route].real if v not in r.text] for route, r in answers.items()}
    masked = {route: values for route, values in masked.items() if values}
    assert not masked, f"a service reads values as read, whatever the team shows people; lost: {masked}"


# Numbers a page prints over several words, a short one only the label in front of it marks, and one alone in a cell.
PHONE, CARD, SSN, LAST_FOUR, CELL_ACCOUNT = (
    "(212) 555-0148",
    "4111 1111 1111 1111",
    "123-45-6789",
    "4410",
    "000123456789",
)
SPLIT_NUMBERS = Sample(
    "split-numbers.pdf",
    _pdf(
        [
            (
                [
                    "Harbor Pine Family Clinic",
                    f"Phone {PHONE}",
                    f"Card {CARD}",
                    f"Account no. {LAST_FOUR}",
                    f"SSN {SSN}",
                    "Next visit in March",
                ],
                [("Account number", CELL_ACCOUNT), ("Visit", "Follow-up")],
                {},
            )
        ]
    ),
    real=(PHONE, CARD, SSN, CELL_ACCOUNT),
    kept=("Next", "visit", "in", "March", "Phone", "Card", "Account"),
)
# What one word of those numbers carries.
PIECES = ("(212)", "555-0148", "4111", "1111", LAST_FOUR, SSN, CELL_ACCOUNT)


def read_at(node: object, at: str = "") -> list[tuple[str, str]]:
    """Every text an answer carries, with the names leading to it ("words.text")."""
    if isinstance(node, str):
        return [(at, node)]
    if isinstance(node, dict):
        inside = cast(dict[str, Any], node)
        return [found for k, v in inside.items() for found in read_at(v, f"{at}.{k}" if at else k)]
    if isinstance(node, list):
        return [found for v in cast(list[Any], node) for found in read_at(v, at)]
    return []


def words_of(answer: dict[str, Any]) -> list[str]:
    """The words a layout or a reading lists, one by one."""
    return [text for at, text in read_at(answer) if at.endswith("words.text")]


def pieces_in(answer: dict[str, Any]) -> dict[str, list[str]]:
    """Each piece of a number that reads as a whole word of the answer's words, blocks, lines or cells, and where."""
    found: dict[str, set[str]] = {}
    for at, text in read_at(answer):
        if at.endswith(".text"):
            for piece in set(PIECES) & set(text.split()):
                found.setdefault(piece, set()).add(at)
    return {piece: sorted(found[piece]) for piece in PIECES if piece in found}


async def test_a_number_split_over_several_words_is_masked_in_the_layout(make: Make) -> None:
    s = make()
    sample = SPLIT_NUMBERS
    one = f"GET {LAYOUT}/{{fileId}}?page=1"
    reading = f"GET {READINGS}/{{fileId}}"
    # The layout's reading is the one read without OCR.
    without_ocr = {"ocr": "off"}
    async with s.client as c:
        fid = await s.stored(sample.body, name=sample.name, mime=PDF)
        s.extractor.masking = Masking(True)
        masked = {
            f"POST {LAYOUT}": await c.post(LAYOUT, json={"fileId": fid}, headers=OPS),
            f"GET {LAYOUT}/{{fileId}}": await c.get(f"{LAYOUT}/{fid}", headers=OPS),
            one: await c.get(f"{LAYOUT}/{fid}", params={"page": 1}, headers=OPS),
            reading: await c.get(f"{READINGS}/{fid}", params=without_ocr, headers=OPS),
        }
        s.extractor.masking = Masking(False)
        shown = {
            "layout": await c.get(f"{LAYOUT}/{fid}", headers=OPS),
            "reading": await c.get(f"{READINGS}/{fid}", params=without_ocr, headers=OPS),
        }
    assert not unanswered({**masked, **shown}), unanswered({**masked, **shown})
    real = {name: r.json()["data"] for name, r in shown.items()}
    for name, answer in real.items():
        apart = [p for p in (*PIECES, *sample.kept) if p not in words_of(answer)]
        assert not apart, f"the {name} lists each piece and each plain word as a word of its own; it lacks {apart}"
        assert CELL_ACCOUNT in [text for at, text in read_at(answer) if at.endswith("cells.text")], (
            f"the {name} holds the account number alone in a table cell"
        )

    leaked = {route: pieces_in(r.json()["data"]) for route, r in masked.items()}
    leaked = {route: pieces for route, pieces in leaked.items() if pieces}
    assert not leaked, (
        "; ".join(f"{route} shows the pieces {list(pieces)} in {pieces}" for route, pieces in leaked.items())
        + " to a team that masks personal data"
    )
    whole = {route: [v for v in sample.real if v in r.text] for route, r in masked.items()}
    whole = {route: values for route, values in whole.items() if values}
    assert not whole, f"a team that masks personal data reads whole numbers: {whole}"

    lost = {route: [k for k in sample.kept if k not in words_of(r.json()["data"])] for route, r in masked.items()}
    lost = {route: words for route, words in lost.items() if words}
    assert not lost, f"masking takes personal data only; these answers lost plain words and labels: {lost}"
    for route, r in masked.items():
        if route == reading:
            same = reading_frame(r.json()["data"]) == reading_frame(real["reading"])
        else:
            page = 1 if route == one else None
            same = layout_frame(r.json()["data"], page) == layout_frame(real["layout"], page)
        assert same, f"{route}: masking changes what a word says, never how many words there are or where they sit"


# A caption printed above a ruled table: the account id reads nowhere else in the file, and the phone is two words.
CAPTION = f"Table 2: account id {SHIPPER_ACCOUNT}, phone {PHONE}"
CAPTIONED_TABLE = Sample(
    "captioned-table.pdf",
    _pdf(
        [
            (
                ["Bluewater Freight Lines", "Two pallets, Rotterdam to Leeds.", CAPTION],
                [("Pallets", "2"), ("Route", "Rotterdam to Leeds")],
                {},
            )
        ]
    ),
    real=(SHIPPER_ACCOUNT, PHONE),
    kept=("Table", "2:", "Pallets", "Route"),
)
# What one word of the caption's numbers carries.
CAPTION_PIECES = (SHIPPER_ACCOUNT, "(212)", "555-0148")


def captions_of(answer: dict[str, Any]) -> list[str]:
    """The caption of each table a reading or a layout holds."""
    return [text for at, text in read_at(answer) if at.endswith("blocks.caption")]


async def test_a_table_caption_and_its_words_are_masked_in_the_reading_and_the_layout(make: Make) -> None:
    s = make()
    sample = CAPTIONED_TABLE
    one = f"GET {LAYOUT}/{{fileId}}?page=1"
    async with s.client as c:
        fid = await s.stored(sample.body, name=sample.name, mime=PDF)
        s.extractor.masking = Masking(True)
        masked = {
            f"POST {READINGS}": await c.post(READINGS, json={"fileId": fid}, headers=OPS),
            f"GET {READINGS}/{{fileId}}": await c.get(f"{READINGS}/{fid}", headers=OPS),
            f"POST {LAYOUT}": await c.post(LAYOUT, json={"fileId": fid}, headers=OPS),
            f"GET {LAYOUT}/{{fileId}}": await c.get(f"{LAYOUT}/{fid}", headers=OPS),
            one: await c.get(f"{LAYOUT}/{fid}", params={"page": 1}, headers=OPS),
        }
        s.extractor.masking = Masking(False)
        shown = {
            "reading": await c.get(f"{READINGS}/{fid}", headers=OPS),
            "layout": await c.get(f"{LAYOUT}/{fid}", headers=OPS),
        }
    assert not unanswered({**masked, **shown}), unanswered({**masked, **shown})
    real = {name: r.json()["data"] for name, r in shown.items()}
    # The file as a team that masks nothing reads it: the caption is the table's, and its numbers are words too.
    assert captions_of(real["reading"]) == [CAPTION], (
        f"the reading takes the line above the table as the table's caption: {captions_of(real['reading'])}"
    )
    assert SHIPPER_ACCOUNT not in "".join(p["text"] for p in real["reading"]["pages"]), (
        "the account id reads in the caption and in no line of the page's text"
    )
    for name, answer in real.items():
        apart = [p for p in (*CAPTION_PIECES, *sample.kept) if not any(p in w for w in words_of(answer))]
        assert not apart, f"the {name} lists each piece of the caption and each plain word as a word; it lacks {apart}"

    leaked = {
        route: sorted({p for piece in CAPTION_PIECES for p in places(r.json()["data"], piece)})
        for route, r in masked.items()
    }
    leaked = {route: where for route, where in leaked.items() if where}
    assert not leaked, (
        "; ".join(f"{route} shows a caption's personal data in {where}" for route, where in leaked.items())
        + " to a team that masks personal data"
    )

    lost = {route: [k for k in sample.kept if k not in words_of(r.json()["data"])] for route, r in masked.items()}
    lost = {route: words for route, words in lost.items() if words}
    assert not lost, f"masking takes personal data only; these answers lost plain words and labels: {lost}"
    for route, r in masked.items():
        answer = r.json()["data"]
        if READINGS in route:
            same = reading_frame(answer) == reading_frame(real["reading"])
            captions = captions_of(answer)
            assert len(captions) == 1 and captions[0].startswith("Table 2:"), (
                f"{route}: a masked caption still says which table it names: {captions}"
            )
        else:
            page = 1 if route == one else None
            same = layout_frame(answer, page) == layout_frame(real["layout"], page)
        assert same, f"{route}: masking changes what a caption and a word say, never how many there are or where"


def _listing(title: str | None, rows: list[tuple[str, str]]) -> bytes:
    """A one-page text-layer PDF of a ruled table whose columns are named by a row of headers, under a `title` that
    spans the table in a row of its own when there is one."""
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=LETTER, invariant=1)
    c.setFont("Helvetica", 12)
    c.drawString(72, 720, "Bluewater Freight Lines")
    left, widths, height, top = 72, (150, 200), 22, 680
    spans = 0 if title is None else 1
    for i in range(len(rows) + spans + 1):
        c.line(left, top - i * height, left + sum(widths), top - i * height)
    for x in (left, left + sum(widths)):
        c.line(x, top, x, top - (len(rows) + spans) * height)
    # No rule between the columns in the title's row: it is one cell over both.
    c.line(left + widths[0], top - spans * height, left + widths[0], top - (len(rows) + spans) * height)
    if title is not None:
        c.drawString(left + 6, top - 15, title)
    for i, row in enumerate(rows, start=spans):
        for x, cell in zip((left, left + widths[0]), row, strict=True):
            c.drawString(x + 6, top - i * height - 15, cell)
    c.showPage()
    c.save()
    return buf.getvalue()


# Lettered account ids in a column only its header marks as personal data, the header on the table's second row.
LISTED_ACCOUNTS = (SHIPPER_ACCOUNT, "BUS-9902")
LISTING_TITLE, LISTING_HEADERS = "Shippers", ("Holder", "Account id")
LISTING_ROWS = [LISTING_HEADERS, ("Dana Reyes", LISTED_ACCOUNTS[0]), ("Omar Haddad", LISTED_ACCOUNTS[1])]
LISTING_KEPT = (LISTING_TITLE, "Holder", "Account", "Bluewater")
TITLED_LISTING = Sample("titled-listing.pdf", _listing(LISTING_TITLE, LISTING_ROWS), LISTED_ACCOUNTS, LISTING_KEPT)
# The same table with its headers on the first row, which masking reads as the columns' names.
PLAIN_LISTING = Sample("plain-listing.pdf", _listing(None, LISTING_ROWS), LISTED_ACCOUNTS, LISTING_KEPT[1:])


def cells_of(answer: dict[str, Any]) -> list[tuple[int, int, str]]:
    """Each table cell a reading or a layout holds: its row, its column and its text."""
    held = [answer] if "blocks" in answer else parts(answer, "pages")
    cells: list[dict[str, Any]] = [c for page in held for b in parts(page, "blocks") for c in parts(b, "cells")]
    return [(int(c["row"]), int(c["col"]), str(c["text"])) for c in cells]


async def test_a_column_named_by_a_header_under_a_title_row_is_masked_in_the_reading_and_the_layout(
    make: Make,
) -> None:
    s = make()
    one = f"GET {LAYOUT}/{{fileId}}?page=1"
    masked: dict[str, httpx.Response] = {}
    shown: dict[str, httpx.Response] = {}
    of: dict[str, Sample] = {}
    async with s.client as c:
        for sample in (PLAIN_LISTING, TITLED_LISTING):
            fid = await s.stored(sample.body, name=sample.name, mime=PDF)
            s.extractor.masking = Masking(True)
            asked = {
                f"POST {READINGS}": await c.post(READINGS, json={"fileId": fid}, headers=OPS),
                f"GET {READINGS}/{{fileId}}": await c.get(f"{READINGS}/{fid}", headers=OPS),
                f"POST {LAYOUT}": await c.post(LAYOUT, json={"fileId": fid}, headers=OPS),
                f"GET {LAYOUT}/{{fileId}}": await c.get(f"{LAYOUT}/{fid}", headers=OPS),
                one: await c.get(f"{LAYOUT}/{fid}", params={"page": 1}, headers=OPS),
            }
            for route, r in asked.items():
                masked[f"{route} of {sample.name}"] = r
                of[f"{route} of {sample.name}"] = sample
            s.extractor.masking = Masking(False)
            shown[f"reading of {sample.name}"] = await c.get(f"{READINGS}/{fid}", headers=OPS)
            shown[f"layout of {sample.name}"] = await c.get(f"{LAYOUT}/{fid}", headers=OPS)
    assert not unanswered({**masked, **shown}), unanswered({**masked, **shown})
    real = {name: r.json()["data"] for name, r in shown.items()}
    # The files as a team that masks nothing reads them: the title alone on the first row, the headers on the second.
    headers = [(1, col, text) for col, text in enumerate(LISTING_HEADERS)]
    for kind in ("reading", "layout"):
        cells = cells_of(real[f"{kind} of {TITLED_LISTING.name}"])
        top = [cell for cell in cells if cell[0] == 0]
        assert top == [(0, 0, LISTING_TITLE)] and set(headers) <= set(cells), (
            f"the {kind} holds the title alone on the table's first row and the headers on its second: {cells}"
        )
        assert {(2, 1, LISTED_ACCOUNTS[0]), (3, 1, LISTED_ACCOUNTS[1])} <= set(cells), (
            f"the {kind} holds each account id in a cell under the header: {cells}"
        )

    first_row = {route: r for route, r in masked.items() if of[route] is PLAIN_LISTING}
    assert not shown_in(first_row, of), (
        "the fixture is one a header masks: with the headers on the first row no account id is shown; "
        + "; ".join(shown_in(first_row, of))
    )
    leaked = shown_in({route: r for route, r in masked.items() if of[route] is TITLED_LISTING}, of)
    assert not leaked, (
        "; ".join(leaked) + " to a team that masks personal data, the column's header being under a title row"
    )

    lost = {route: [k for k in of[route].kept if k not in r.text] for route, r in masked.items()}
    lost = {route: words for route, words in lost.items() if words}
    assert not lost, f"masking takes personal data only; these answers lost the title, a header or a name: {lost}"
    for route, r in masked.items():
        answer, name = r.json()["data"], of[route].name
        if READINGS in route:
            same = reading_frame(answer) == reading_frame(real[f"reading of {name}"])
        else:
            page = 1 if route.startswith(one) else None
            same = layout_frame(answer, page) == layout_frame(real[f"layout of {name}"], page)
        assert same, f"{route}: masking changes what a cell and a word say, never how many there are or where"


# Words that are not personal data, to fill a long page.
PLAIN = ("two", "pallets", "from", "Rotterdam", "to", "Leeds", "due", "in", "March")
# A value's words and the 0-based place of the one a run of words ends on: a phone number that is two words, and a
# lettered account id only the two words before it mark as personal data.
PHONE_WORDS, PHONE_ENDS_ON = ("(212)", "555-0148"), 0
ACCOUNT_WORDS, ACCOUNT_ENDS_ON = ("account", "id", SHIPPER_ACCOUNT), 1
ACROSS_PIECES = ("(212)", "555-0148", SHIPPER_ACCOUNT)


def long_page(
    number: int, count: int, value: tuple[str, ...], ends_on: int, last: int, *, plain: tuple[str, ...] = PLAIN
) -> list[LayoutWord]:
    """A page of `count` words, each in a box of its own, with `value` printed so that its word `ends_on` is word
    `last` of the page (0-based) and the next of its words follows."""
    texts = [plain[i % len(plain)] for i in range(count)]
    first = last - ends_on
    texts[first : first + len(value)] = value
    return [
        {
            "page": number,
            "text": text,
            "box": [(i % 40) / 40, (i // 40) / 1000, (i % 40) / 40 + 0.02, (i // 40) / 1000 + 0.0008],
            "conf": 0.9,
        }
        for i, text in enumerate(texts)
    ]


def worded(words: list[LayoutWord]) -> Layout:
    """A layout of words alone: no block, line or cell holds any of them, so only the words beside one can mask it."""
    pages = sorted({w["page"] for w in words})
    return {
        "engine": "text",
        "pages": [{"number": n, "width": 612.0, "height": 792.0, "source": "text"} for n in pages],
        "blocks": [],
        "words": words,
    }


def test_a_value_printed_across_the_end_of_a_run_of_words_is_masked() -> None:
    # The 0-based place of the last word of the first run of a page's words and of the second, which starts before
    # the first ends.
    run, back = masking._RUN, masking._OVERLAP  # pyright: ignore[reportPrivateUsage]
    ends = (run - 1, 2 * run - back - 1)
    count = 900
    assert ends[1] + 1 < count and 0 <= back < run, f"a page of {count} words holds two ends of a run: {ends}"
    # One page for each value at each end, since a piece a page hides once is hidden wherever it reads on that page.
    cases = [
        (value, ends_on, last)
        for value, ends_on in ((PHONE_WORDS, PHONE_ENDS_ON), (ACCOUNT_WORDS, ACCOUNT_ENDS_ON))
        for last in ends
    ]
    words = [
        w for n, (value, ends_on, last) in enumerate(cases, start=1) for w in long_page(n, count, value, ends_on, last)
    ]
    layout = worded(words)
    for n, (value, ends_on, last) in enumerate(cases, start=1):
        on_page = [w["text"] for w in words if w["page"] == n]
        assert (on_page[last], on_page[last + 1]) == (value[ends_on], value[ends_on + 1]), (
            f"page {n} prints {value[ends_on]!r} as the last word of a run and {value[ends_on + 1]!r} as the next"
        )

    seen = masking.masked_layout(layout)

    shown = sorted({(w["page"], w["text"]) for w in seen["words"] if any(p in w["text"] for p in ACROSS_PIECES)})
    assert not shown, (
        f"a value printed across the end of a run of {run} words reads in the words of a masked layout, "
        f"as (page, word): {shown}"
    )
    assert len(seen["words"]) == len(words) == count * len(cases), "masking changes no count of words"
    assert [(w["page"], w["box"], w["conf"]) for w in seen["words"]] == [
        (w["page"], w["box"], w["conf"]) for w in words
    ], "masking changes what a word says, never its page, its box or how surely it was read"
    changed = sorted(
        {
            (was["page"], was["text"])
            for was, now in zip(words, seen["words"], strict=True)
            if was["text"] != now["text"]
        }
    )
    assert {text for _, text in changed} == set(ACROSS_PIECES) and len(changed) == 2 * len(ends) + len(ends), (
        f"masking takes the pieces of a value only; every other word, a label among them, reads as printed: {changed}"
    )
    assert (seen["engine"], seen["pages"], seen["blocks"]) == (layout["engine"], layout["pages"], []), seen["pages"]

    # Reading a page's words in runs is what bounds a long page: 20,000 words, the same few over and over as a
    # printed table repeats them, with a value across a run's end.
    long = worded(long_page(1, 20_000, PHONE_WORDS, PHONE_ENDS_ON, ends[0], plain=PLAIN[:3]))
    began = time.perf_counter()
    quick = masking.masked_layout(long)
    took = time.perf_counter() - began
    assert not [w["text"] for w in quick["words"] if any(p in w["text"] for p in ACROSS_PIECES)], (
        "the value across the end of a run is masked on a long page too"
    )
    assert took < 5, f"a page of 20,000 words is masked in under 5 seconds; it took {took:.1f}"


# The words of a long line, some on it far more often than others, as in a printed list.
LINE_WORDS = ("of", "to", "in", "the", "of", "to", *PLAIN, "crates", "carrier", "depot", "signed", "sheet", "noon")


def test_a_long_page_on_one_line_is_masked_in_a_bounded_time() -> None:
    # One number under its label every 25 words, as a list exported without line ends prints it.
    printed: list[str] = []
    for n in range(3_000):
        printed += ("SSN", PATIENT_SSN) if n % 25 == 12 else (LINE_WORDS[n * n % 97 % len(LINE_WORDS)],)
        if n % 7 == 0:
            printed.append(f"lot-{n}")
    line = " ".join(printed)
    page: dict[str, Any] = {
        "number": 1,
        "text": line,
        "blocks": [{"id": "b1", "text": line, "lines": [{"text": line}]}],
        "words": [{"text": word} for word in printed],
    }

    began = time.process_time()
    seen = masking.masked_reading({"pages": [page]})
    took = time.process_time() - began

    [shown] = parts(seen, "pages")
    [block] = parts(shown, "blocks")
    [on_line] = parts(block, "lines")
    places = {
        "text": shown["text"].split(),
        "block": block["text"].split(),
        "line": on_line["text"].split(),
        "words": [w["text"] for w in parts(shown, "words")],
    }
    assert PATIENT_SSN not in str(seen), "the number reads nowhere in the masked answer"
    for place, words in places.items():
        assert len(words) == len(printed), f"{place}: {len(words)} words are shown of {len(printed)}"
        changed = {was for was, now in zip(printed, words, strict=True) if was != now}
        assert changed == {PATIENT_SSN}, f"{place}: only the number is hidden, not {sorted(changed)[:10]}"
    assert took < 3, f"a line of {len(printed)} words is masked in under 3 seconds; it took {took:.1f}"


# A lettered id only its label marks, on a line that also prints the word such an id is shown as: the rule leaves
# nothing in the id's own place.
LEFT_OUT_LINE = ("Account", "number", SHIPPER_ACCOUNT, "[account]")
# What a reader of masked values is shown in place of a text with nothing left, which no save takes back.
NOTHING_LEFT = "••••"


def test_a_piece_the_rule_leaves_nothing_in_place_of_is_shown_as_the_text_no_save_takes_back() -> None:
    words: list[LayoutWord] = [
        {"page": 1, "text": text, "box": [i / 10, 0.1, i / 10 + 0.05, 0.12], "conf": 0.9}
        for i, text in enumerate(LEFT_OUT_LINE)
    ]

    seen = masking.masked_layout(worded(words))

    shown = [w["text"] for w in seen["words"]]
    assert shown == [*LEFT_OUT_LINE[:2], NOTHING_LEFT, LEFT_OUT_LINE[3]], (
        f"the id is shown as {NOTHING_LEFT}, one of the texts a save refuses, and every other word as printed: {shown}"
    )


# The names a file gives its own parts: a sheet named with an SSN, a sheet named with the lettered id its own column
# holds under a label, and a sheet whose name says nothing. Each is longer than a sheet is read, so a warning names it.
PLAIN_SHEET, PLAIN_FIELD = "Rates", "visit_reason"
NAMED = (PATIENT_SSN, PATIENT_ACCOUNT)
SHEETS = (PATIENT_SSN, PATIENT_ACCOUNT, PLAIN_SHEET)
TITLE, AUTHOR = f"Rates for SSN {PATIENT_SSN}", f"Call {PHONE}"


def workbook() -> bytes:
    """A workbook of three sheets of four rows each, with a title and an author in its properties."""
    book = openpyxl.Workbook()
    first = book.active
    assert first is not None
    book.remove(first)
    for name in SHEETS:
        sheet = book.create_sheet(name)
        sheet.append(["Holder", "Account id"])
        for holder in ("Dana", "Omar", "Lee"):
            sheet.append([holder, PATIENT_ACCOUNT if name == PATIENT_ACCOUNT else "none"])
    book.properties.title = TITLE
    book.properties.creator = AUTHOR
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


# A fillable form whose fields are named as the sheets are; the page prints the lettered id after its label.
NAMED_FORM = _pdf(
    [
        (
            ["Harbor Pine Family Clinic", f"Account id {PATIENT_ACCOUNT}", "Your follow-up visit is booked."],
            [],
            {PATIENT_SSN: "yes", PATIENT_ACCOUNT: "no", PLAIN_FIELD: "check-up"},
        )
    ]
)


def names_in(reading: dict[str, Any]) -> dict[str, list[str]]:
    """The names a reading carries around its text: each table's sheet, each warning of the file and each form
    field's name."""
    pages = parts(reading, "pages")
    facts: dict[str, Any] = reading.get("facts") or {}
    warnings: list[str] = facts.get("warnings") or []
    return {
        "pages.blocks.sheet": [str(b["sheet"]) for p in pages for b in parts(p, "blocks") if b.get("sheet")],
        "facts.warnings": warnings,
        "pages.formFields.name": [str(f.get("name")) for p in pages for f in parts(p, "formFields")],
    }


def a_view_step(s: Service) -> dict[str, str]:
    """A workflow step's service token that may read the team's readings."""
    token = service_token(
        dev_service_signer(), service="agents", audience="documents", tenant_id=s.tenant,
        scopes=["documents:view", "documents:run"], team_id="team_ops",
    )  # fmt: skip
    return {"Authorization": f"Bearer {token}"}


async def read_by_each(s: Service, c: httpx.AsyncClient, fid: str) -> dict[str, httpx.Response]:
    """A file's reading as a masked reader gets it when it is first read and when it is fetched, then as a service
    and as a person in a team that masks nothing fetch it."""
    s.extractor.masking = Masking(True)
    answers = {
        f"POST {READINGS} (masked)": await c.post(READINGS, json={"fileId": fid}, headers=OPS),
        f"GET {READINGS}/{{fileId}} (masked)": await c.get(f"{READINGS}/{fid}", headers=OPS),
        "a service": await c.get(f"{READINGS}/{fid}", headers=a_view_step(s)),
    }
    s.extractor.masking = Masking(False)
    answers["a person in a team that masks nothing"] = await c.get(f"{READINGS}/{fid}", headers=OPS)
    return answers


async def test_a_person_in_a_masking_team_reads_no_personal_data_in_a_sheets_name_a_warning_or_a_form_fields_name(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A sheet is read up to two rows here, so each of the workbook's sheets is cut short and named in a warning.
    monkeypatch.setattr(spreadsheet, "MAX_ROWS_PER_SHEET", 2)
    s = make()
    async with s.client as c:
        answers = {
            "rates.xlsx": await read_by_each(s, c, await s.stored(workbook(), name="rates.xlsx", mime=XLSX)),
            "form.pdf": await read_by_each(s, c, await s.stored(NAMED_FORM, name="form.pdf", mime=PDF)),
        }
    wrong: list[str] = []
    for name, by in answers.items():
        assert not unanswered(by), unanswered(by)
        *masked, service, plain = by.items()
        kept = names_in(plain[1].json()["data"])
        for reader, r in (service, plain):
            names = names_in(r.json()["data"])
            if name == "rates.xlsx":
                warned = [[sheet for sheet in SHEETS if sheet in warning] for warning in names["facts.warnings"]]
                if names["pages.blocks.sheet"] != [*SHEETS] or warned != [[sheet] for sheet in SHEETS]:
                    wrong.append(f"{name}: {reader} reads each sheet's name on its table and in its warning: {names}")
            elif names["pages.formFields.name"] != [*NAMED, PLAIN_FIELD]:
                wrong.append(f"{name}: {reader} reads each form field's name: {names}")
        for route, r in masked:
            names = names_in(r.json()["data"])
            shown = {at: [v for v in NAMED if any(v in said for said in found)] for at, found in names.items()}
            if any(shown.values()):
                shown = {at: values for at, values in shown.items() if values}
                wrong.append(f"{name}, {route}: a person in a team that masks personal data reads {shown}")
            if {at: len(found) for at, found in names.items()} != {at: len(found) for at, found in kept.items()}:
                wrong.append(f"{name}, {route}: masking changes a name, never how many sheets, warnings or fields")
            # A warning is not judged by what it holds (test_masked_answers.py), so it is not counted here.
            plain_names = [
                said
                for at, found in names.items()
                if at != "facts.warnings"
                for said in found
                if PLAIN_SHEET in said or PLAIN_FIELD in said
            ]
            if len(plain_names) != 1:
                wrong.append(
                    f"{name}, {route}: masking takes personal data only; a name that holds none is lost: {names}"
                )
    assert not wrong, "\n".join(wrong)


async def test_a_person_in_a_masking_team_reads_no_personal_data_in_a_files_title_or_author(make: Make) -> None:
    s = make()
    async with s.client as c:
        by = await read_by_each(s, c, await s.stored(workbook(), name="rates.xlsx", mime=XLSX))
    assert not unanswered(by), unanswered(by)
    *masked, service, plain = by.items()
    for reader, r in (service, plain):
        facts = r.json()["data"]["facts"]
        assert (facts["title"], facts["author"]) == (TITLE, AUTHOR), (
            f"{reader} reads the title and the author the file's properties hold: {facts}"
        )
    for route, r in masked:
        facts = r.json()["data"]["facts"]
        held = [v for v in (PATIENT_SSN, PHONE) if v in f"{facts['title']} {facts['author']}"]
        assert not held, f"{route}: a person in a team that masks personal data reads {held} in the title or author"
        assert (str(facts["title"]).split()[0], str(facts["author"]).split()[0]) == ("Rates", "Call"), (
            f"{route}: masking takes personal data only: {facts['title']!r}, {facts['author']!r}"
        )
