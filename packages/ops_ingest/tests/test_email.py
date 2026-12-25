# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
from __future__ import annotations

import importlib
from email.message import EmailMessage
from typing import Any

import pytest

from ops_ingest.models import Paragraph, ParsedDocument, Table
from ops_ingest.parsers import parse
from ops_ingest.parsers.html import parse_html

SLOTS_CSV = b"Dock,Window,Carrier\nD4,06:00-08:00,Harbour Line\nD7,09:30-11:00,Ridgeway Haulage\n"

CLINIC_HTML = """<html><head><script>trackOpen("reminder-pixel");</script></head><body>
<h1>Before your visit</h1>
<p>Please arrive <b>fifteen minutes</b> early and bring your <em>referral letter</em> with you.</p>
</body></html>
"""


def test_an_email_reads_its_headers_body_and_attachments() -> None:
    subject = "Delivery slots for week 32"
    message = EmailMessage()
    message["From"] = "Dispatch <dispatch@northgate-freight.example>"
    message["To"] = "receiving@alder-foods.example"
    message["Date"] = "Mon, 03 Aug 2026 07:45:00 +0000"
    message["Subject"] = subject
    message.set_content(
        "The slots for next week are attached.\n\nTrailers arriving outside their window wait at gate 2.\n"
    )
    message.add_attachment(SLOTS_CSV, maintype="text", subtype="csv", filename="slots.csv")
    message.add_attachment(b"PK\x05\x06" + bytes(18), maintype="application", subtype="zip", filename="archive.zip")

    doc = parse(message.as_bytes(), filename="delivery-slots.eml")

    assert doc.title == subject
    first = doc.sections[0]
    assert (first.heading_path, first.level) == ([subject], 1)
    header_lines = first.blocks[0]
    assert isinstance(header_lines, Paragraph)
    assert "From: Dispatch <dispatch@northgate-freight.example>" in header_lines.text.splitlines()
    assert "Date: Mon, 03 Aug 2026 07:45:00 +0000" in header_lines.text.splitlines()
    body = [b.text for s in doc.sections for b in s.blocks if isinstance(b, Paragraph)]
    assert "Trailers arriving outside their window wait at gate 2." in body
    [(path, table)] = [(s.heading_path, b) for s in doc.sections for b in s.blocks if isinstance(b, Table)]
    assert path == [subject, "slots.csv"]
    assert table.headers == ["Dock", "Window", "Carrier"]
    assert ["D7", "09:30-11:00", "Ridgeway Haulage"] in table.rows
    assert [w for w in doc.warnings if "archive.zip" in w and "not read" in w]


def test_an_html_only_email_reads_its_body_through_the_html_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    email_reader = importlib.import_module("ops_ingest.parsers.email")
    calls: list[bytes] = []

    def spy(data: bytes, *args: Any, **kwargs: Any) -> ParsedDocument:
        calls.append(data)
        return parse_html(data, *args, **kwargs)

    monkeypatch.setattr(email_reader, "parse_html", spy)
    message = EmailMessage()
    message["From"] = "Front desk <frontdesk@willowbrook-clinic.example>"
    message["To"] = "patient@example.org"
    message["Date"] = "Tue, 10 Nov 2026 16:20:00 +0000"
    message["Subject"] = "Your appointment on Thursday"
    message.set_content(CLINIC_HTML, subtype="html")

    doc = parse(message.as_bytes(), filename="appointment.eml")

    [html_body] = calls
    assert b"<h1>Before your visit</h1>" in html_body
    text = doc.plain_text()
    assert "Please arrive fifteen minutes early and bring your referral letter with you." in text
    assert "<" not in text.replace("<frontdesk@willowbrook-clinic.example>", "")
    assert "trackOpen" not in text
