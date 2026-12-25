# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Written documents: a document made of sections, stored as one Markdown file that gets a new version on every
section write. Sections are ranges of that text, so holds, deletes and downloads cover them as they do any file.

Only a signed-in person writes one; an API key and a service token are refused. Reading one needs files.view. Text is
made safe where it is stored, so every reader of the bytes (the pane, a download, a PDF) gets the same inert text."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import cast

from pydantic import JsonValue

from ops_access import can
from ops_files.models import (
    UploadRequest,
    WrittenConflict,
    WrittenDocument,
    WrittenIn,
    WrittenSection,
    WrittenSectionOutline,
    WrittenSectionWrite,
    WrittenSource,
    WrittenSourceIn,
)
from ops_files.service import (
    FileMissingError,
    InvalidUploadError,
    NotScannedError,
    check_limits,
    default_class,
    display_name,
    retain_until,
)
from ops_files.store import FileRow, NewUpload, NewVersion, RevisionRow, UploadClaim, WrittenStore
from ops_files.tenant_files import LEVELS, WRITTEN_PURPOSE, IdempotencyConflictError, TenantFiles, Who
from ops_service_kit.errors import Conflict, Forbidden
from ops_service_kit.logging import get_logger
from ops_storage.base import ObjectNotFoundError, StreamingObjectStore
from ops_store import isolation

log = get_logger(__name__)

MIME = "text/markdown"
# Writers that keep committing between a compose and its commit; a turn's own writes arrive one after another.
_ATTEMPTS = 10
# Across all of a document's sections.
MAX_SOURCES = 200
# What this service writes on a stored section; any other key is carried through each write as it was.
_STORED = frozenset({"key", "title", "start", "end", "changedRevision"})

_ALLOWED = r"(?!\s*(?:<|&lt;)?(?:https?:|mailto:))"
# An inline link or image, or a link definition at the start of a line (also inside a quote or a list). The destination
# must open with an allowed scheme as written, so no entity or escape can spell another one.
_OTHER_LINK = re.compile(rf"(?:\]\(|^[ \t>*+\-0-9.)]*\[(?:\\.|[^\[\]\\])*\]:){_ALLOWED}", re.IGNORECASE | re.MULTILINE)

# An image, unless its "!" is escaped.
_IMAGE = re.compile(r"(?<!\\)(?:\\\\)*(!\[[^\n]{0,80})")
_DESTINATION = re.compile(r"\s*\S{0,80}")


def safe_text(text: str) -> str:
    """Markdown with raw HTML escaped; refused when it holds an image or links anywhere but http, https or mailto,
    naming what was refused. Escaping text a
    second time changes nothing, so what is read back can be written again."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    if image := _IMAGE.search(text):
        raise InvalidUploadError(f'A written document holds no images. Refused: "{image[1]}".')
    if found := _OTHER_LINK.search(text):
        # An inline link is matched from its "](", so its label is read back from before the match.
        start = max(text.rfind("[", 0, found.start()), found.start() - 80, 0) if found[0] == "](" else found.start()
        tail = _DESTINATION.match(text, found.end())
        shown = text[start : tail.end() if tail else found.end()].strip()
        raise InvalidUploadError(
            f'A link in a written document starts with http:, https: or mailto:. Refused: "{shown}". '
            'To keep "[word]:" at the start of a line as words, write it as "\\[word]:".'
        )
    # A quote's own ">" markers stay; with every "<" escaped they cannot close a tag.
    lines: list[str] = []
    for line in text.replace("<", "&lt;").split("\n"):
        quoted = re.match(r"(?: {0,3}> ?)*", line)
        head = quoted.end() if quoted else 0
        lines.append(line[:head] + line[head:].replace(">", "&gt;"))
    return "\n".join(lines)


def _line(value: str) -> str:
    """A title as one safe line."""
    title = safe_text(" ".join(value.split()))
    if not title:
        raise InvalidUploadError("A title is not blank.")
    return title


@dataclass
class _Section:
    key: str
    title: str
    text: str
    changed: int
    sources: list[dict[str, JsonValue]]
    extra: dict[str, JsonValue] = field(default_factory=dict[str, JsonValue])


def _compose(title: str, sections: Sequence[_Section]) -> tuple[bytes, list[dict[str, JsonValue]]]:
    """The file's bytes and each section's range in them, counted in characters."""
    text = f"# {title}\n"
    ranges: list[dict[str, JsonValue]] = []
    for s in sections:
        text += f"\n## {s.title}\n\n"
        start, end = len(text), len(text) + len(s.text)
        ours: dict[str, JsonValue] = {"key": s.key, "title": s.title, "start": start, "end": end}
        ranges.append({**s.extra, **ours, "changedRevision": s.changed})
        text += f"{s.text}\n"
    return text.encode(), ranges


class WrittenDocuments:
    def __init__(self, files: TenantFiles) -> None:
        self._files = files
        self._rows = WrittenStore(files.engine)

    async def start(self, who: Who, body: WrittenIn, *, idempotency_key: str | None = None) -> WrittenDocument:
        self._may_write(who)
        claim: UploadClaim | None = None
        if idempotency_key is not None:
            claim = self._files.claim_for(who, idempotency_key, body)
            if (held := await self._files.held_claim(claim)) is not None:
                return await self._replay(who, held, claim)
        # The document keeps the title as typed, made safe; only the file's name is cleaned.
        title = _line(body.title)
        name = f"{display_name(body.title.replace('/', '-').replace(chr(92), '-'))[:250]}.md"
        sections = [_Section(s.key, _line(s.title), "", 1, []) for s in body.sections]
        data, ranges = _compose(title, sections)
        config = await self._files.config_for(who.tenant_id)
        upload = UploadRequest(name=name, size=len(data), mime=MIME, purpose=WRITTEN_PURPOSE)
        check_limits(config, upload)
        chosen = await self._files.retention_chosen(who.tenant_id, WRITTEN_PURPOSE)
        retention = config.retention_class(chosen or default_class(config, upload))
        store, _ = await self._files.upload_placement(who.tenant_id, WRITTEN_PURPOSE)
        file_id, now = self._files.new_id(), self._files.now()
        key = await self._put(store, who, file_id, data)
        new: NewUpload = {
            "id": file_id, "tenant_id": who.tenant_id, "team": who.team, "name": name, "mime": MIME,
            "size": len(data), "purpose": WRITTEN_PURPOSE, "status": "available", "scan_status": "clean",
            "sensitivity": "confidential", "sensitivity_suggested": True, "retention_class_id": retention.id,
            "delete_after": self._files.delete_after(retention), "immutable": False,
            "storage_backend": store.backend, "storage_container": store.container, "storage_key": key,
            "declared_size": len(data), "uploaded_by": who.actor, "uploaded_at": now, "version_count": 1,
        }  # fmt: skip
        revision = RevisionRow(
            file_id=file_id,
            version=1,
            tenant_id=who.tenant_id,
            team=who.team,
            number=1,
            turn_id=body.turn_id,
            run_id=body.run_id,
            thread_id=body.thread_id,
            author=who.actor,
            author_kind="person",
            title=title,
            section_key=None,
            type_id=body.type_id,
            type_version=body.type_version,
            sections=ranges,
            sources={},
            created_at=now,
        )
        try:
            winner = await self._rows.create(new, self._version(1, data, key, who), revision, claim=claim)
        except BaseException:
            await self._discard(store, file_id, key)
            raise
        if winner is not None and claim is not None:
            # A concurrent start with the same key committed first; nothing of this one was written.
            await asyncio.to_thread(store.delete, key)
            return await self._replay(who, winner, claim)
        await self._keep(who, store, file_id, key)
        return self._document(revision, sections)

    async def _replay(self, who: Who, held: tuple[str, str], claim: UploadClaim) -> WrittenDocument:
        """The document an Idempotency-Key already made, at its newest revision; refused as an upload's is."""
        file_id, request_hash = held
        if request_hash != claim["request_hash"]:
            raise IdempotencyConflictError("this Idempotency-Key was used for a different request")
        try:
            return await self.get(who, file_id)
        except FileMissingError:
            raise IdempotencyConflictError("the document this Idempotency-Key created has been deleted") from None

    async def get(self, who: Who, file_id: str, *, revision: int | None = None) -> WrittenDocument:
        # The rows are read in one transaction, closed before the bytes are read from storage.
        async with isolation.request_transaction():
            row = await self._written(who, file_id)
            found = await self._rows.revision(file_id, revision)
            if found is None:
                raise FileMissingError(f"{file_id} revision {revision}")
            store, _ = await self._files.placement(row)
        return self._document(found, await self._sections(store, row, found))

    async def write_section(self, who: Who, file_id: str, key: str, body: WrittenSectionWrite) -> WrittenDocument:
        """One section's new text as the next revision. The same text and sources again store nothing."""
        for _ in range(_ATTEMPTS):
            newest, row, store, sections, target = await self._latest(who, file_id, key)
            text = safe_text(body.text)
            sources = [s.model_dump(mode="json", by_alias=True, exclude_none=True) for s in body.sources]
            if (text, sources) == (target.text, target.sources):
                return self._document(newest, sections)
            later = await self._rows.later(file_id, body.base_revision)
            own = body.turn_id is not None and all(r.turn_id == body.turn_id and r.author == who.actor for r in later)
            if body.base_revision > newest.version or (later and not own):
                raise self._stale(newest, sections, target)
            total = len(sources) + sum(len(s.sources) for s in sections if s is not target)
            if total > MAX_SOURCES:
                raise InvalidUploadError(
                    f"A written document holds at most {MAX_SOURCES} sources; this write would make {total}."
                )
            sensitivity = await self._sensitivity(who, row, body.sources)
            number = newest.version + 1
            target.text, target.sources, target.changed = text, sources, number
            data, ranges = _compose(newest.title, sections)
            config = await self._files.config_for(who.tenant_id)
            check_limits(config, UploadRequest(name=row.file.name, size=len(data), mime=MIME, purpose=WRITTEN_PURPOSE))
            stored = await self._put(store, who, file_id, data)
            same_turn = body.turn_id is not None and body.turn_id == newest.turn_id and newest.author == who.actor
            revision = newest.model_copy(
                update={
                    "version": number,
                    "number": newest.number if same_turn else newest.number + 1,
                    "turn_id": body.turn_id,
                    "run_id": body.run_id,
                    "author": who.actor,
                    "author_kind": "person",
                    "section_key": key,
                    "sections": ranges,
                    "sources": {s.key: s.sources for s in sections if s.sources},
                    "created_at": self._files.now(),
                }
            )
            try:
                version = self._version(number, data, stored, who)
                committed = await self._rows.append(version, revision, sensitivity=sensitivity)
            except BaseException:
                await self._discard(store, file_id, stored)
                raise
            if committed:
                await self._keep(who, store, file_id, stored)
                return self._document(revision, sections)
            # Another writer committed first: these bytes are no version's. Compose again from theirs.
            await asyncio.to_thread(store.delete, stored)
        newest, _, _, sections, target = await self._latest(who, file_id, key)
        raise self._stale(newest, sections, target)

    async def _latest(
        self, who: Who, file_id: str, key: str
    ) -> tuple[RevisionRow, FileRow, StreamingObjectStore, list[_Section], _Section]:
        """The document as a write of section `key` finds it, refused when this caller may not write it."""
        # The newest revision is read before the file's row, so the sensitivity raised from the row is never older
        # than the revision a write follows.
        newest = await self._rows.revision(file_id)
        row = await self._written(who, file_id)
        self._may_write(who)
        if newest is None:
            raise FileMissingError(file_id)
        store, _proxy = await self._files.placement(row)
        sections = await self._sections(store, row, newest)
        target = next((s for s in sections if s.key == key), None)
        if target is None:
            raise FileMissingError(f"{file_id} section {key}")
        return newest, row, store, sections, target

    async def _discard(self, store: StreamingObjectStore, file_id: str, key: str) -> None:
        """Deletes the text of a revision whose commit raised. It is kept when a version row holds `key` (the commit
        went through and its reply was lost) or when that cannot be looked up: a stray object is the lesser harm
        than a revision with no text. Shielded, so a cancelled request follows the same rule."""

        async def unless_held() -> None:
            try:
                held = await self._rows.holds(file_id, key)
            except Exception:
                log.exception("files.written_object_kept", file_id=file_id)
                return
            if not held:
                await asyncio.to_thread(store.delete, key)

        await asyncio.shield(unless_held())

    async def _written(self, who: Who, file_id: str) -> FileRow:
        row = await self._files.owned(who, file_id)
        if row.file.purpose != WRITTEN_PURPOSE:
            raise FileMissingError(file_id)
        return row

    @staticmethod
    def _may_write(who: Who) -> None:
        """A signed-in person who may read and create the team's files. An API key holds neither cell, and a service
        with nobody behind it writes none."""
        if who.person is None:
            raise InvalidUploadError("A written document is written by a signed-in person.")
        can(who.person, "files", "view", team=who.team, what="files")
        can(who.person, "files", "create", team=who.team, what="files")

    async def _sensitivity(self, who: Who, row: FileRow, sources: Sequence[WrittenSourceIn]) -> str:
        """The file's level raised to its sources': every file a source names, whatever its kind, looked up here as
        this caller; restricted for knowledge, whose level is not known to this service; the baseline for an app's
        record. A file the caller may not read is missing, as another team's is."""
        levels = [row.file.sensitivity]
        levels += ["restricted" for source in sources if source.kind == "knowledge"]
        for file_id in dict.fromkeys(source.file_id for source in sources if source.file_id):
            try:
                levels.append((await self._files.owned(who, file_id)).file.sensitivity)
            except Forbidden:
                raise FileMissingError(file_id) from None
        return max(levels, key=LEVELS.index)

    async def _sections(self, store: StreamingObjectStore, row: FileRow, revision: RevisionRow) -> list[_Section]:
        held = next((v for v in row.versions if v.version == revision.version), None)
        if held is None:
            # The revision committed after `row` was read.
            row = await self._files.owned_row(row.file.id)
            held = next((v for v in row.versions if v.version == revision.version), None)
        if held is None:
            raise FileMissingError(f"{row.file.id} revision {revision.version}")
        if held.scan_status != "clean":
            raise NotScannedError(f"{row.file.id} version {held.version} scan is {held.scan_status}")
        try:
            text = b"".join([chunk async for chunk in store.open_read(held.storage_key)]).decode()
        except ObjectNotFoundError:
            # A delete removes the bytes before the rows.
            raise FileMissingError(row.file.id) from None
        out: list[_Section] = []
        for s in revision.sections:
            key, start, end = str(s["key"]), cast(int, s["start"]), cast(int, s["end"])
            sources = revision.sources.get(key, [])
            extra = {name: value for name, value in s.items() if name not in _STORED}
            changed = cast(int, s["changedRevision"])
            out.append(_Section(key, str(s["title"]), text[start:end], changed, sources, extra))
        return out

    async def _put(self, store: StreamingObjectStore, who: Who, file_id: str, data: bytes) -> str:
        """The bytes under a key of their own, so a writer that loses the race deletes only what it stored."""

        async def once() -> AsyncIterator[bytes]:
            yield data

        key = f"{who.tenant_id}/{who.team}/{WRITTEN_PURPOSE}/{file_id}/{self._files.new_id()}"
        await store.put_stream(key, once(), content_type=MIME)
        return key

    def _version(self, number: int, data: bytes, key: str, who: Who) -> NewVersion:
        return {
            "version": number,
            "digest": hashlib.sha256(data).hexdigest(),
            "size": len(data),
            "storage_key": key,
            "uploaded_by": who.actor,
            "uploaded_at": self._files.now(),
            "current": True,
        }

    async def _keep(self, who: Who, store: StreamingObjectStore, file_id: str, key: str) -> None:
        """Puts a committed version's object under the file's hold and write-once retention, read after the commit so
        a hold placed while it was written is seen."""
        row = await self._files.owned(who, file_id)
        config = await self._files.config_for(who.tenant_id)
        try:
            if row.hold is not None:
                await asyncio.to_thread(store.set_legal_hold, key, True)
            if config.retention_class(row.file.retention_class_id).worm and row.file.delete_after is not None:
                await asyncio.to_thread(store.set_retention, key, retain_until(row.file.delete_after), "compliance")
        except ObjectNotFoundError:
            raise FileMissingError(file_id) from None

    def _stale(self, newest: RevisionRow, sections: Sequence[_Section], target: _Section) -> Conflict:
        details = WrittenConflict(
            revision=newest.version,
            version=newest.number,
            sections=[WrittenSectionOutline(key=s.key, title=s.title, changed_revision=s.changed) for s in sections],
            section=_reply(target),
        )
        return Conflict(
            "This document changed after you read it. Read it again, then write.",
            code="stale_revision",
            details=details.model_dump(mode="json", by_alias=True),
        )

    @staticmethod
    def _document(revision: RevisionRow, sections: Sequence[_Section]) -> WrittenDocument:
        return WrittenDocument(
            id=revision.file_id,
            title=revision.title,
            revision=revision.version,
            version=revision.number,
            thread_id=revision.thread_id,
            sections=[_reply(s) for s in sections],
        )


def _reply(s: _Section) -> WrittenSection:
    return WrittenSection(
        key=s.key,
        title=s.title,
        text=s.text,
        sources=[WrittenSource.model_validate(x) for x in s.sources],
        changed_revision=s.changed,
    )
