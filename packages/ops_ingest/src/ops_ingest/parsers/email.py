# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Saved email messages (.eml). The subject is the title and the first heading, with the sender, recipients and date
on the lines under it; the body follows as text; each attachment is read by the reader of its own format under a
heading that is its file name.

The body is read by the text reader, or by the HTML reader when the message has no plain part, so a message reads as a
page of the same words would. An attachment no reader can read is named in a warning with the reason, never left out
without a word. Pictures placed inside the body (a logo in a signature) are not attachments and are skipped.
`read_email` gives the parts on their own, for a caller that lays them out another way."""

from __future__ import annotations

import email
import zipfile
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from pathlib import PurePosixPath

from ops_ingest.models import ParsedDocument, ParsingSettings, SourceMetadata, Table
from ops_ingest.parsers.builder import DocumentBuilder
from ops_ingest.parsers.html import parse_html
from ops_ingest.parsers.text import parse_text

EMAIL_MIME = "message/rfc822"
#: The header lines read under the subject, in this order.
HEADER_LINES = ("From", "To", "Cc", "Date")
NO_READER = "there is no reader for this kind of file"
NOT_OPENED = "it could not be opened"
OLDER_FORMAT = "it is in an older format; save it in the current format and attach it again"
NO_NAME = "attachment"


@dataclass
class Attachment:
    name: str
    #: What its format's reader read, or None when it was not read.
    read: ParsedDocument | None = None
    #: Why it was not read, in words for a person.
    reason: str | None = None


@dataclass
class Email:
    subject: str
    #: "From: ..." and the other header lines, as the message wrote them.
    headers: list[str]
    body: ParsedDocument | None
    attachments: list[Attachment] = field(default_factory=list[Attachment])
    sender: str | None = None
    sent: str | None = None


def _body(message: EmailMessage, *, filename: str, parsing: ParsingSettings, clean: bool, mark: bool) -> ParsedDocument:
    part = message.get_body(preferencelist=("plain", "html"))
    content = part.get_content() if part is not None else ""
    text = content if isinstance(content, str) else ""
    if part is not None and part.get_content_subtype() == "html":
        return parse_html(text.encode(), filename=filename, clean=clean, parsing=parsing, mark=mark)
    return parse_text(text.encode(), filename=filename, mime_type="text/plain", parsing=parsing)


def _attachment(part: EmailMessage, parsing: ParsingSettings) -> Attachment:
    # Imported here: `parse` reads an email through this module, so its module imports this one.
    from ops_ingest.parsers import (  # noqa: PLC0415
        LegacyFormatError,
        OcrUnavailableError,
        TooLargeError,
        UnreadableDeckError,
        UnsupportedFormatError,
        parse,
    )
    from ops_ingest.reading.models import ReadingError  # noqa: PLC0415

    name = PurePosixPath(part.get_filename() or NO_NAME).name or NO_NAME
    content = part.get_content()
    if isinstance(content, EmailMessage):
        # A message attached to a message is a message file of its own.
        data, mime = content.as_bytes(), EMAIL_MIME
    else:
        payload = part.get_payload(decode=True)
        data, mime = (payload if isinstance(payload, bytes) else b""), part.get_content_type()
    try:
        try:
            return Attachment(name, parse(data, filename=name, mime_type=mime, parsing=parsing))
        except LegacyFormatError:
            raise
        except UnsupportedFormatError:
            # Mail programs label attachments loosely; the file name may still say what it is.
            return Attachment(name, parse(data, filename=name, parsing=parsing))
    except LegacyFormatError:
        return Attachment(name, reason=OLDER_FORMAT)
    except UnsupportedFormatError:
        return Attachment(name, reason=NO_READER)
    except TooLargeError:
        return Attachment(name, reason="it is too large")
    except OcrUnavailableError:
        return Attachment(name, reason="it is a scan and OCR is not installed")
    except ReadingError as e:
        return Attachment(name, reason="it needs a password to open" if e.code == "locked_file" else NOT_OPENED)
    except (UnreadableDeckError, zipfile.BadZipFile, KeyError, ValueError, OSError):
        return Attachment(name, reason=NOT_OPENED)


def read_email(
    data: bytes, *, filename: str, parsing: ParsingSettings | None = None, clean: bool = False, mark: bool = False
) -> Email:
    """The message's parts, each read: its subject and header lines, its body, and every attachment."""
    parsing = parsing or ParsingSettings()
    message = email.message_from_bytes(data, policy=policy.default)
    subject = " ".join(str(message["Subject"] or "").split()) or PurePosixPath(filename).stem
    headers = [f"{name}: {message[name]}" for name in HEADER_LINES if message[name]]
    attachments = [
        _attachment(part, parsing)
        for part in message.iter_attachments()
        if not (part.get_content_disposition() == "inline" and part.get_content_maintype() == "image")
    ]
    try:
        sent = message["Date"].datetime.isoformat() if message["Date"] else None
    except (AttributeError, TypeError, ValueError):
        sent = None
    return Email(
        subject=subject,
        headers=headers,
        body=_body(message, filename=filename, parsing=parsing, clean=clean, mark=mark),
        attachments=attachments,
        sender=str(message["From"]) if message["From"] else None,
        sent=sent,
    )


def _under(builder: DocumentBuilder, doc: ParsedDocument, levels: int, keep: bool, name: str = "") -> None:
    """Adds a read document under the current heading, its own headings `levels` deeper. A heading that only says
    the file's `name` again (a CSV's one table is headed by its file name) is left out: the attachment's heading
    already says it."""
    again = {name, PurePosixPath(name).stem} - {""}
    for section in doc.sections:
        if section.heading_path and section.heading_path[-1] not in again:
            marks = {"furniture": section.furniture, "main": section.main}
            builder.heading(section.heading_path[-1], section.level + levels, **marks)
        for block in section.blocks:
            if isinstance(block, Table):
                builder.table(
                    block.headers,
                    block.rows,
                    caption=block.caption,
                    sheet=block.sheet,
                    keep_as_table=keep,
                    furniture=block.furniture,
                    main=block.main,
                )
            else:
                builder.paragraph(block.text, furniture=block.furniture, main=block.main)
    builder.removed_chars += doc.removed_chars


def parse_email(
    data: bytes,
    *,
    filename: str,
    parsing: ParsingSettings | None = None,
    fields: dict[str, str] | None = None,
    clean: bool = False,
    mark: bool = False,
) -> ParsedDocument:
    parsing = parsing or ParsingSettings()
    message = read_email(data, filename=filename, parsing=parsing, clean=clean, mark=mark)
    builder = DocumentBuilder()
    builder.heading(message.subject, 1)
    builder.paragraph("\n".join(message.headers))
    if message.body is not None:
        _under(builder, message.body, 1, parsing.tables)
        builder.warnings.extend(message.body.warnings)
    for attachment in message.attachments:
        if attachment.read is None:
            builder.warnings.append(f"Attachment {attachment.name} was not read: {attachment.reason}.")
            continue
        builder.heading(attachment.name, 2)
        _under(builder, attachment.read, 2, parsing.tables, attachment.name)
        builder.warnings.extend(f"Attachment {attachment.name}: {w}" for w in attachment.read.warnings)
    source = SourceMetadata(
        filename=filename,
        mime_type=EMAIL_MIME,
        size_bytes=len(data),
        title=message.subject,
        author=message.sender,
        created=message.sent,
        fields=fields or {},
    )
    return builder.build(title=message.subject, source=source)
