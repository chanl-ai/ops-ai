# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
from __future__ import annotations

import importlib
import io
import zipfile
from collections.abc import Callable
from email.message import EmailMessage
from typing import Any

import pytest
from docx import Document
from openpyxl import Workbook

from ops_ingest.models import Paragraph, ParsedDocument, Table
from ops_ingest.parsers import parse
from ops_ingest.parsers.html import parse_html
from tests.conftest import fixture_bytes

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


# ---------------------------------------------------------------------------------------------------------
# Limits and parts that cannot be read: the email still reads, and what was left out is named
# ---------------------------------------------------------------------------------------------------------

BODY = "The signed terms are attached; the new rate starts on the first of March."


def _message(subject: str = "Terms for the spring lanes") -> EmailMessage:
    message = EmailMessage()
    message["From"] = "Contracts <contracts@harbour-line.example>"
    message["To"] = "planning@alder-foods.example"
    message["Date"] = "Wed, 11 Feb 2026 09:10:00 +0000"
    message["Subject"] = subject
    message.set_content(BODY + "\n")
    return message


def _not_read(doc: ParsedDocument, name: str) -> list[str]:
    """The warnings saying the attachment called `name` was not read."""
    return [w for w in doc.warnings if name in w and "not read" in w]


def _paragraph_texts(doc: ParsedDocument) -> list[str]:
    return [b.text for s in doc.sections for b in s.blocks if isinstance(b, Paragraph)]


def _nested_messages(depth: int) -> bytes:
    """A forwarded chain: each message carries a note and the message before it as an attachment, `depth` deep.
    Written as bytes because the standard library cannot write a chain this deep."""
    chain = f"Subject: Level {depth}\r\nContent-Type: text/plain\r\n\r\nNote at level {depth}.\r\n".encode()
    for level in range(depth - 1, 0, -1):
        mark = f"level-{level}"
        head = (
            f"Subject: Level {level}\r\nMIME-Version: 1.0\r\n"
            f'Content-Type: multipart/mixed; boundary="{mark}"\r\n\r\n'
            f"--{mark}\r\nContent-Type: text/plain\r\n\r\nNote at level {level}.\r\n"
            f"--{mark}\r\nContent-Type: message/rfc822\r\n"
            f'Content-Disposition: attachment; filename="level-{level + 1}.eml"\r\n\r\n'
        )
        chain = head.encode() + chain + f"\r\n--{mark}--\r\n".encode()
    return chain


def test_messages_nested_far_too_deep_stop_being_opened_and_the_email_still_reads() -> None:
    doc = parse(_nested_messages(200), filename="forwarded-chain.eml")

    texts = _paragraph_texts(doc)
    assert "Note at level 1." in texts and "Note at level 2." in texts, texts[:6]
    assert "Note at level 200." not in texts
    assert [w for w in doc.warnings if "not read" in w], doc.warnings


def test_an_email_with_thousands_of_attachments_reads_some_and_says_the_rest_were_not_read() -> None:
    sent = 5000
    message = _message()
    for number in range(sent):
        message.add_attachment(f"Pallet {number} checked.\n", filename=f"pallet-{number:04}.txt")

    doc = parse(message.as_bytes(), filename="pallet-checks.eml")

    read = [s.heading_path[-1] for s in doc.sections if s.heading_path and s.heading_path[-1].startswith("pallet-")]
    assert "pallet-0000.txt" in read and BODY in _paragraph_texts(doc)
    assert len(read) < sent, f"all {len(read)} attachments were read"
    assert [w for w in doc.warnings if "not read" in w], doc.warnings


def test_an_attachment_in_a_charset_nobody_knows_is_named_and_the_rest_reads() -> None:
    message = _message()
    message.add_attachment("Gate 2 is closed on Fridays.\n", filename="gate-notes.txt")
    message.add_attachment(SLOTS_CSV, maintype="text", subtype="csv", filename="slots.csv")
    notes = next(p for p in message.iter_attachments() if p.get_filename() == "gate-notes.txt")
    notes.set_param("charset", "x-unknown-9")

    doc = parse(message.as_bytes(), filename="terms.eml")

    assert BODY in _paragraph_texts(doc)
    assert [t.headers for t in doc.tables] == [["Dock", "Window", "Carrier"]], doc.tables
    assert [w for w in doc.warnings if "gate-notes.txt" in w], doc.warnings


def test_a_body_in_a_charset_nobody_knows_does_not_stop_the_attachments_being_read() -> None:
    message = _message()
    message.add_attachment(SLOTS_CSV, maintype="text", subtype="csv", filename="slots.csv")
    body = message.get_body(preferencelist=("plain",))
    assert body is not None
    body.set_param("charset", "x-unknown-9")

    doc = parse(message.as_bytes(), filename="terms.eml")

    assert [t.headers for t in doc.tables] == [["Dock", "Window", "Carrier"]], doc.tables
    assert doc.warnings, "nothing says the body could not be read as written"


def _with_member(archive: bytes, name: str, content: bytes) -> bytes:
    """The zip with the member called `name` replaced by `content`."""
    source = zipfile.ZipFile(io.BytesIO(archive))
    assert name in source.namelist(), source.namelist()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            target.writestr(item, content if item.filename == name else source.read(item.filename))
    return out.getvalue()


def _docx_with_broken_xml() -> bytes:
    document = Document()
    document.add_paragraph("The rate is 4.5 percent.")
    out = io.BytesIO()
    document.save(out)
    return _with_member(out.getvalue(), "word/document.xml", b"<w:document><w:body><w:p>cut off here")


def _xlsx_with_broken_xml() -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["Lane", "Rate"])
    sheet.append(["Rotterdam to Lyon", 1250])
    out = io.BytesIO()
    book.save(out)
    return _with_member(out.getvalue(), "xl/worksheets/sheet1.xml", b"<worksheet><sheetData><row>cut off here")


@pytest.mark.parametrize(
    ("name", "subtype", "build"),
    [
        ("terms.docx", "vnd.openxmlformats-officedocument.wordprocessingml.document", _docx_with_broken_xml),
        ("rates.xlsx", "vnd.openxmlformats-officedocument.spreadsheetml.sheet", _xlsx_with_broken_xml),
    ],
    ids=["docx", "xlsx"],
)
def test_an_attached_office_file_whose_xml_is_broken_is_listed_as_not_read(
    name: str, subtype: str, build: Callable[[], bytes]
) -> None:
    message = _message()
    message.add_attachment(build(), maintype="application", subtype=subtype, filename=name)

    doc = parse(message.as_bytes(), filename="terms.eml")

    assert BODY in _paragraph_texts(doc)
    assert _not_read(doc, name), doc.warnings


def _locked_office_file() -> bytes:
    """A Word file saved with a password: not a zip but a compound file whose `EncryptedPackage` stream holds the
    encrypted document."""
    return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(504) + "EncryptedPackage".encode("utf-16-le") + bytes(992)


def test_an_attached_office_file_saved_with_a_password_says_it_needs_the_password() -> None:
    message = _message()
    message.add_attachment(
        _locked_office_file(),
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename="terms.docx",
    )

    doc = parse(message.as_bytes(), filename="terms.eml")

    assert BODY in _paragraph_texts(doc)
    [warning] = _not_read(doc, "terms.docx")
    assert "password" in warning, warning


def test_an_attached_file_its_reader_reports_as_locked_says_it_needs_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Locked(ValueError):
        code = "locked_file"

    def locked_terms(data: bytes, *, filename: str, **kwargs: Any) -> ParsedDocument:
        if filename == "terms.docx":
            raise Locked("terms.docx is locked with a password")
        return parse(data, filename=filename, **kwargs)

    monkeypatch.setattr(importlib.import_module("ops_ingest.parsers"), "parse", locked_terms)
    terms = io.BytesIO()
    Document().save(terms)
    message = _message()
    message.add_attachment(
        terms.getvalue(),
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename="terms.docx",
    )

    doc = parse(message.as_bytes(), filename="terms.eml")

    assert BODY in _paragraph_texts(doc)
    [warning] = _not_read(doc, "terms.docx")
    assert "password" in warning, warning


# ---------------------------------------------------------------------------------------------------------
# An attachment whose name does not say what it is: its content type does
# ---------------------------------------------------------------------------------------------------------


def test_a_pdf_attached_under_a_name_without_an_extension_is_read_as_a_pdf() -> None:
    message = _message()
    message.add_attachment(fixture_bytes("policy.pdf"), maintype="application", subtype="pdf", filename="Invoice")

    doc = parse(message.as_bytes(), filename="terms.eml")

    assert not _not_read(doc, "Invoice"), doc.warnings
    under_its_name = [s for s in doc.sections if s.heading_path[:2] == [doc.title, "Invoice"]]
    words = " ".join(b.text for s in under_its_name for b in s.blocks if isinstance(b, Paragraph))
    assert "A late payment fee of $25 applies" in words, [s.heading_path for s in doc.sections]
    assert [t.headers for t in doc.tables] == [["Card", "Annual fee", "Foreign transaction fee"]], doc.tables


def test_a_text_attachment_without_a_file_name_is_read() -> None:
    note = "Bay 3 is kept for chilled goods."
    message = _message()
    message.add_attachment(note + "\n")
    [part] = message.iter_attachments()
    assert part.get_filename() is None and part.get_content_type() == "text/plain"

    doc = parse(message.as_bytes(), filename="terms.eml")

    assert not _not_read(doc, "attachment"), doc.warnings
    assert note in _paragraph_texts(doc) and BODY in _paragraph_texts(doc)


@pytest.mark.parametrize("data", [b"", b" \r\n\n  \r\n"], ids=["no bytes", "only blank lines"])
def test_an_empty_email_file_says_it_is_empty(data: bytes) -> None:
    doc = parse(data, filename="blank.eml")

    assert [w for w in doc.warnings if "empty" in w.lower()], doc.warnings


def test_an_email_without_a_subject_is_titled_by_its_file_name_and_invents_no_subject() -> None:
    message = EmailMessage()
    message["From"] = "Yard office <yard@northgate-freight.example>"
    message["To"] = "drivers@northgate-freight.example"
    message.set_content("Gate 2 reopens on Monday.\n")

    doc = parse(message.as_bytes(), filename="gate-notice.eml")

    assert doc.title == "gate-notice"
    lines = [line for text in _paragraph_texts(doc) for line in text.splitlines()]
    assert "Gate 2 reopens on Monday." in lines
    assert not [line for line in lines if line.startswith("Subject:")], lines
