"""Files a person locked, by failure mode: a password-locked PDF called damaged, a PDF that opens without a password
(only its printing or copying restricted) refused, and a Word or Excel file saved with a password called damaged.
Each reason must say the file is locked and what to upload instead."""

from __future__ import annotations

import io
from typing import Any

import httpx
import pytest
from reportlab.lib import pdfencrypt
from reportlab.pdfgen import canvas

from ops_identity.fastapi import DEV_TEAM

from .conftest import intakes
from .test_bases_and_sources import data
from .test_sync import file_source

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def encrypted_pdf(user_password: str) -> bytes:
    """A one-page PDF encrypted with `user_password` (empty: it opens freely, with printing and copying restricted)."""
    out = io.BytesIO()
    lock = pdfencrypt.StandardEncryption(user_password, ownerPassword="owner-only", canPrint=0, canCopy=0)
    pdf = canvas.Canvas(out, encrypt=lock)
    pdf.drawString(72, 720, "Salary band B4 runs from 72,000 to 88,000.")
    pdf.save()
    return out.getvalue()


def password_saved_office_file() -> bytes:
    """What Word and Excel write for a file saved with a password: an OLE compound file holding an `EncryptedPackage`
    stream instead of the zip. Synthetic: the header signature and the stream's directory name, nothing else."""
    return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504 + "EncryptedPackage".encode("utf-16-le") + b"\x00" * 512


async def synced(client: httpx.AsyncClient, files: list[tuple[str, bytes, str]]) -> dict[str, dict[str, Any]]:
    src = await file_source(client)
    ids = [
        (await intakes[client].put("t", DEV_TEAM, body, name=name, mime=mime, actor="james")).file_id
        for name, body, mime in files
    ]
    data(await client.post(f"/v1/sources/{src['id']}/files", json={"fileIds": ids}))
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    return {i["path"]: i for i in data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]}


def says_locked(item: dict[str, Any], name: str) -> bool:
    error = str(item.get("error") or "")
    plain = name not in error and "/" not in error and "Pdfminer" not in error and "zip" not in error.lower()
    unlocked = "without a password" in error and item.get("errorClass") == "parse"  # a locked file is not "no text"
    return item["status"] == "failed" and "password" in error.lower() and unlocked and plain


async def test_a_locked_pdf_says_it_is_locked_and_a_restricted_one_is_read(client: httpx.AsyncClient) -> None:
    items = await synced(
        client,
        [
            ("salary-bands.pdf", encrypted_pdf("open-sesame"), "application/pdf"),
            ("restricted.pdf", encrypted_pdf(""), "application/pdf"),
        ],
    )
    assert says_locked(items["salary-bands.pdf"], "salary-bands.pdf"), items["salary-bands.pdf"]
    assert items["restricted.pdf"]["status"] == "indexed", items["restricted.pdf"]


@pytest.mark.parametrize(("name", "mime"), [("pay.docx", DOCX), ("pay.xlsx", XLSX)])
async def test_a_password_saved_word_or_excel_file_says_it_is_locked(
    client: httpx.AsyncClient, name: str, mime: str
) -> None:
    items = await synced(client, [(name, password_saved_office_file(), mime)])
    assert says_locked(items[name], name), items[name]
