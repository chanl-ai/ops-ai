# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Saved email messages (.eml). The subject is the title and the first heading, with the sender, recipients and date
on the lines under it; the body follows as text; each attachment is read by the reader of its own format under a
heading that is its file name.

The body is read by the text reader, or by the HTML reader when the message has no plain part, so a message reads as a
page of the same words would. An attachment no reader can read is named in a warning with the reason, never left out
without a word. Pictures placed inside the body (a logo in a signature) are not attachments and are skipped.
`read_email` gives the parts on their own, for a caller that lays them out another way.

A file is read up to `MAX_ATTACHMENTS` attachments, counted over the messages attached inside it too, and messages
inside messages are opened `MAX_DEPTH` deep; what is past either limit is named as not read. A part that cannot be read
as it is written (an encoding nobody knows, broken XML) is named the same way and the rest of the email still reads."""

from __future__ import annotations

import codecs
import email
import zipfile
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage, MIMEPart
from pathlib import PurePosixPath
from typing import cast

from ops_ingest.models import ParsedDocument, ParsingSettings, SourceMetadata, Table
from ops_ingest.parsers.builder import DocumentBuilder
from ops_ingest.parsers.html import parse_html
from ops_ingest.parsers.text import decode, parse_text

EMAIL_MIME = "message/rfc822"
#: The header lines read under the subject, in this order.
HEADER_LINES = ("From", "To", "Cc", "Date")
NO_READER = "there is no reader for this kind of file"
NOT_OPENED = "it could not be opened"
OLDER_FORMAT = "it is in an older format; save it in the current format and attach it again"
LOCKED = "it needs a password to open"
#: The code on a reader's error for a file saved with a password.
LOCKED_CODE = "locked_file"
NO_NAME = "attachment"
#: How many attachments one file is read for, the attachments of messages attached inside it counted too.
MAX_ATTACHMENTS = 100
#: How deep a message attached to a message is opened: 1 is the file itself.
MAX_DEPTH = 5
TOO_DEEP = f"it is a message inside {MAX_DEPTH} others, and messages are opened {MAX_DEPTH} deep"
PAST_LIMIT = f"an email is read up to {MAX_ATTACHMENTS} attachments"


@dataclass
class Attachment:
    name: str
    #: What its format's reader read, or None when it was not read.
    read: ParsedDocument | None = None
    #: Why it was not read, in words for a person.
    reason: str | None = None
    #: Its bytes when no reader here reads its kind of file, for a caller that has another reader.
    data: bytes | None = field(default=None, repr=False)


@dataclass
class Email:
    #: The subject as the message wrote it; empty when it has none.
    subject: str
    #: "From: ..." and the other header lines, as the message wrote them.
    headers: list[str]
    body: ParsedDocument | None
    attachments: list[Attachment] = field(default_factory=list[Attachment])
    sender: str | None = None
    sent: str | None = None
    #: What could not be read as written, in words for a person.
    warnings: list[str] = field(default_factory=list[str])


@dataclass
class _Limits:
    """What is left to open in one file, shared by every message inside it."""

    attachments: int = MAX_ATTACHMENTS
    depth: int = 1


def _unknown_charset(part: MIMEPart) -> str | None:
    """The encoding the part names when no decoder knows it."""
    charset = part.get_content_charset()
    if charset is None:
        return None
    try:
        codecs.lookup(charset)
    except LookupError:
        return charset
    return None


def _as_text(part: MIMEPart) -> str:
    """The part's bytes read as text without the encoding it names."""
    payload = part.get_payload(decode=True)
    return decode(payload) if isinstance(payload, bytes) else ""


def _body(message: EmailMessage, *, filename: str, parsing: ParsingSettings, clean: bool, mark: bool) -> ParsedDocument:
    part = message.get_body(preferencelist=("plain", "html"))
    unknown = _unknown_charset(part) if part is not None else None
    if part is None:
        text = ""
    elif unknown:
        text = _as_text(part)
    else:
        content = part.get_content()
        text = content if isinstance(content, str) else ""
    if part is not None and part.get_content_subtype() == "html":
        body = parse_html(text.encode(), filename=filename, clean=clean, parsing=parsing, mark=mark)
    else:
        body = parse_text(text.encode(), filename=filename, mime_type="text/plain", parsing=parsing)
    if unknown:
        body.warnings.append(f"The body names the encoding {unknown}, which is not known; it was read as plain text.")
    return body


def _attachment(part: EmailMessage, parsing: ParsingSettings, limits: _Limits) -> Attachment:
    # Imported here: `parse` reads an email through this module, so its module imports this one.
    from ops_ingest.parsers import (  # noqa: PLC0415
        LegacyFormatError,
        OcrUnavailableError,
        TooLargeError,
        UnsupportedFormatError,
        detect_mime,
        parse,
    )
    from ops_ingest.reading import locked_office_file  # noqa: PLC0415

    name = PurePosixPath(part.get_filename() or NO_NAME).name or NO_NAME
    try:
        if part.get_content_type() == EMAIL_MIME:
            # A message attached to a message is a message file of its own, read within the same limits.
            if limits.depth >= MAX_DEPTH:
                return Attachment(name, reason=TOO_DEEP)
            inner: object = part.get_content()
            if not isinstance(inner, EmailMessage):
                return Attachment(name, reason=NOT_OPENED)
            inner = cast("EmailMessage", inner)
            limits.depth += 1
            try:
                # Read as the message it already is: writing a long chain out as bytes again would not end.
                return Attachment(name, _parse(inner, filename=name, parsing=parsing, limits=limits))
            finally:
                limits.depth -= 1
        payload = part.get_payload(decode=True)
        data, mime = (payload if isinstance(payload, bytes) else b""), part.get_content_type()
        try:
            named = detect_mime(name)
        except UnsupportedFormatError:
            # The name does not say what the file is; the part's own content type may, and the reader is asked below.
            named = mime
        if locked_office_file(data, mime) or locked_office_file(data, named):
            return Attachment(name, reason=LOCKED)
        try:
            read = parse(data, filename=name, mime_type=mime, parsing=parsing)
        except LegacyFormatError:
            raise
        except UnsupportedFormatError:
            # Mail programs label attachments loosely; the file name may still say what it is.
            read = parse(data, filename=name, parsing=parsing)
        if unknown := _unknown_charset(part):
            read.warnings.append(f"it names the encoding {unknown}, which is not known; it was read as plain text")
        return Attachment(name, read)
    except LegacyFormatError:
        return Attachment(name, reason=OLDER_FORMAT)
    except UnsupportedFormatError:
        payload = part.get_payload(decode=True)
        return Attachment(name, reason=NO_READER, data=payload if isinstance(payload, bytes) else None)
    except TooLargeError:
        return Attachment(name, reason="it is too large")
    except OcrUnavailableError:
        return Attachment(name, reason="it is a scan and OCR is not installed")
    except ValueError as e:
        # A reader refuses a file with a ValueError of its own; the one for a file saved with a password carries
        # this code, whichever reader raised it.
        return Attachment(name, reason=LOCKED if getattr(e, "code", None) == LOCKED_CODE else NOT_OPENED)
    except RecursionError:
        return Attachment(name, reason=TOO_DEEP)
    except (zipfile.BadZipFile, LookupError, OSError, SyntaxError):
        # SyntaxError is what the XML readers raise for a part that is not well formed.
        return Attachment(name, reason=NOT_OPENED)


def read_email(
    data: bytes, *, filename: str, parsing: ParsingSettings | None = None, clean: bool = False, mark: bool = False
) -> Email:
    """The message's parts, each read: its subject and header lines, its body, and every attachment."""
    return _read(
        _opened(data), filename=filename, parsing=parsing or ParsingSettings(), clean=clean, mark=mark, limits=_Limits()
    )


def _opened(data: bytes) -> EmailMessage:
    return email.message_from_bytes(data, policy=policy.default)


def _read(
    message: EmailMessage, *, filename: str, parsing: ParsingSettings, clean: bool, mark: bool, limits: _Limits
) -> Email:
    subject = " ".join(str(message["Subject"] or "").split())
    headers = [f"{name}: {message[name]}" for name in HEADER_LINES if message[name]]
    attachments: list[Attachment] = []
    warnings: list[str] = []
    past = 0
    for part in message.iter_attachments():
        if part.get_content_disposition() == "inline" and part.get_content_maintype() == "image":
            continue
        if limits.attachments <= 0:
            past += 1
            continue
        limits.attachments -= 1
        attachments.append(_attachment(part, parsing, limits))
    if past:
        warnings.append(f"{past} more attachments were not read: {PAST_LIMIT}.")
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
        warnings=warnings,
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
    return _parse(
        _opened(data),
        filename=filename,
        size=len(data),
        parsing=parsing or ParsingSettings(),
        fields=fields,
        clean=clean,
        mark=mark,
    )


def _parse(
    opened: EmailMessage,
    *,
    filename: str,
    parsing: ParsingSettings,
    size: int = 0,
    fields: dict[str, str] | None = None,
    clean: bool = False,
    mark: bool = False,
    limits: _Limits | None = None,
) -> ParsedDocument:
    message = _read(opened, filename=filename, parsing=parsing, clean=clean, mark=mark, limits=limits or _Limits())
    builder = DocumentBuilder()
    # A message without a subject is titled by its file, and no subject is made up for it.
    title = message.subject or PurePosixPath(filename).stem
    builder.heading(title, 1)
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
    builder.warnings.extend(message.warnings)
    written = message.body is not None and any(section.blocks for section in message.body.sections)
    if not (message.headers or message.subject or message.attachments or written):
        builder.warnings.append(f"{filename} is empty: it holds no message.")
    source = SourceMetadata(
        filename=filename,
        mime_type=EMAIL_MIME,
        size_bytes=size,
        title=title,
        author=message.sender,
        created=message.sent,
        fields=fields or {},
    )
    return builder.build(title=title, source=source)
