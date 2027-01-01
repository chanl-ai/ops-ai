"""The built-in Files and Document types tools (install flag `file_tools`): `read_file` gives an agent the full
text of a file its team uploaded, from the file's reading in documents-service (OCR on auto, so a scan is read; no
model is asked), and `read_document` reads one of the team's document types' fields from a file, an extraction like any
other. Both are documents-service's own reads,
called as the calling run's tenant and team, so another team's file or type is never found. A knowledge base's file
is read only when whoever is behind the call may read knowledge (`readable_by`): the person it acts for, or the
person or key that calls. A service call with nobody behind it, such as a schedule, reads as the team. They run
behind the tool gateway as the platform's local tools, so grants, the call log and the team's write rules apply as
to any tool.

The document tools beside them are in document_tools.py.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import cast

from ops_agent_kernel.ports import ToolOutcome
from ops_documents_client import (
    READING,
    READING_PENDING,
    DocumentNotFound,
    DocumentsClient,
    DocumentsRefused,
    reading_text,
)
from ops_files_client import FileInfo, FileNotFound, FilesClient, FilesRefused, readable_by
from ops_identity import ActingForTokens, Principal
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import Json

from .document_tools import CallOrigin, DocumentTools
from .modules.seed import DOCUMENT_TOOL_NAMES, FILE_TOOL_NAMES, FILE_TOOL_TIMEOUT_MS

READ_FILE, READ_DOCUMENT = FILE_TOOL_NAMES
# A file's text past this is cut, with a note: one long contract would otherwise fill the model's context.
TEXT_LIMIT = 20_000
# A large file's read is waited for within the operation's timeout, then the agent is told to ask again; the next ask
# finds the same read by its key.
WAIT_S = FILE_TOOL_TIMEOUT_MS / 1000 - 5
POLL_S = 1.0
# Files a name search offers when it matches several.
MATCHES = 10
# What an agent is told when the files service refuses: fixed sentences, never the refusal's own text.
FILES_NOT_REACHED = "The team's files cannot be reached right now. Try again in a moment."
FILES_NOT_SEARCHED = "The team's files cannot be searched right now. Try again in a moment."
# What a person who names a file is told when none they may open is among the newest matches, in one sentence that
# holds whatever the cause: no such name, a knowledge file they may not read, or a file older than the matches read.
NO_FILE_TO_OPEN = (
    "No file named {name} that the person asking may open is among the newest files of that name, because none has "
    "that name, or it belongs to a knowledge base and the person asking may not read knowledge, or it is an older "
    "file, so give the file's id."
)


def _reason(answer: Json, otherwise: str) -> str:
    """Why documents-service could not read the file, as it said it."""
    error = cast(Json, answer.get("error") or {})
    return str(error.get("message") or otherwise)


def _may_read(person: Principal | None, file: FileInfo, team: str) -> bool:
    """Whether the call may read the file; `file` is its own detail, since a list row names no references."""
    if person is None:
        return True
    try:
        readable_by(person, file, team=team)
    except Forbidden:
        return False
    return True


class FileTools:
    def __init__(
        self,
        files: FilesClient,
        documents: DocumentsClient,
        *,
        wait_s: float = WAIT_S,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        ocr: str = "auto",
        people: ActingForTokens | None = None,
        written_wait_s: float | None = None,
    ) -> None:
        """`ocr` is the OCR mode read_file reads with (settings.attachments_ocr). `people` and
        `written_wait_s` (settings.tools_letter_timeout_s) are the document tools' (DocumentTools)."""
        self.files, self.documents = files, documents
        self.wait_s, self.sleep, self.ocr = wait_s, sleep, ocr
        self.written = DocumentTools(files, people=people, wait_s=written_wait_s)

    async def run(
        self,
        tool: str,
        arguments: Json,
        *,
        tenant: str,
        team: str | None,
        person: Principal | None = None,
        origin: CallOrigin | None = None,
    ) -> ToolOutcome:
        """`person` is whose rights the read is checked with; None for a call with nobody behind it. `origin` is where
        the call comes from, which a document's write records."""
        if not team:
            return ToolOutcome(False, {"error": "A file belongs to a team; this call acts in none."})
        if tool in DOCUMENT_TOOL_NAMES:
            return await self.written.run(tool, arguments, tenant, team, person=person, origin=origin or CallOrigin())
        found = await self._file(tenant, team, str(arguments.get("file") or "").strip(), person)
        if isinstance(found, ToolOutcome):
            return found
        if found.scan.status != "clean":
            # files-service serves no bytes until a scan clears the file; documents-service would refuse it too.
            return ToolOutcome(
                False, {"error": f"{found.name} is not cleared by the virus scan yet ({found.scan.status})."}
            )
        try:
            if tool == READ_FILE:
                return await self._text(tenant, team, found)
            return await self._fields(tenant, team, found, str(arguments.get("documentType") or "").strip())
        except DocumentNotFound:
            return ToolOutcome(False, {"error": f"{found.name} cannot be read: the team holds no such file."})
        except DocumentsRefused as e:
            # The reason documents-service gave (an unreadable file, a type with no fields), never a stack.
            return ToolOutcome(False, {"error": f"{found.name} could not be read: {e.message}", "code": e.code})

    async def _file(self, tenant: str, team: str, ref: str, person: Principal | None) -> FileInfo | ToolOutcome:
        """The team's file with this id, or the one file named so; a name matching several lists them. A name finds
        and lists only what `person` may read, so the answer never says a file they may not read exists."""
        if not ref:
            return ToolOutcome(False, {"error": "Name the file: its id, or its name."})
        try:
            found = await self.files.get(tenant, team, ref)
        except FileNotFound:
            pass
        except FilesRefused as e:
            if e.status not in (400, 404, 422):
                return ToolOutcome(False, {"error": FILES_NOT_REACHED})
        else:
            if _may_read(person, found, team):
                return found
            why = "This file belongs to a knowledge base, and the person asking may not read knowledge."
            return ToolOutcome(False, {"error": why, "code": "role_required"})
        try:
            matches = await self.files.find(tenant, team, ref, limit=MATCHES)
            # More files of that name may exist than are listed: the search read as many as it may, or a person is
            # behind the call, whose reply must not differ by the files held back from them.
            stopped = person is not None or len(matches) >= MATCHES
            if person is not None:
                details = await self._details(tenant, team, matches)
                matches = [f for f in details if f is not None and _may_read(person, f, team)]
        except FilesRefused:
            # One fixed sentence: the refusal's own text is the files service's, not something to tell an agent.
            return ToolOutcome(False, {"error": FILES_NOT_SEARCHED})
        exact = [f for f in matches if f.name.lower() == ref.lower()]
        picks = exact or matches
        if len(picks) == 1:
            return picks[0]
        if not picks:
            if person is None:
                return ToolOutcome(False, {"error": f"The team has no file named {ref}."})
            # One answer, whole, whether nothing matched, every match was held back, or a file they may open is
            # older than the matches read, so it is no hint that a file of that name exists; it names the reasons
            # that may apply, and only the name as it was typed.
            return ToolOutcome(False, {"error": NO_FILE_TO_OPEN.format(name=ref)})
        listed = [{"fileId": f.id, "name": f.name, "type": f.mime} for f in picks]
        error = f"Several of the team's files match {ref}; name one by its id."
        if stopped:
            # The list is not every file of that name.
            return ToolOutcome(False, {"error": error, "files": listed, "more": True})
        return ToolOutcome(False, {"error": error, "files": listed})

    async def _details(self, tenant: str, team: str, files: list[FileInfo]) -> list[FileInfo | None]:
        """Each file with what uses it, read together; the first failure is raised as itself, not as a group."""
        try:
            async with asyncio.TaskGroup() as group:
                reads = [group.create_task(self._detail(tenant, team, f.id)) for f in files]
        except ExceptionGroup as failed:
            raise failed.exceptions[0] from None
        return [r.result() for r in reads]

    async def _detail(self, tenant: str, team: str, file_id: str) -> FileInfo | None:
        """One file with what uses it; None when it was deleted since it was listed."""
        try:
            return await self.files.get(tenant, team, file_id)
        except FileNotFound:
            return None

    async def _finished(self, tenant: str, team: str, answer: Json) -> Json:
        """The extraction once it has finished, waiting for a large file's background read within the deadline."""
        ends = time.monotonic() + self.wait_s
        while answer.get("status") in READING and time.monotonic() < ends:
            await self.sleep(POLL_S)
            answer = await self.documents.extraction(tenant, team, str(answer["id"]))
        return answer

    async def _text(self, tenant: str, team: str, file: FileInfo) -> ToolOutcome:
        answer = await self.documents.reading(
            tenant, team, file.id, ocr=self.ocr, wait_s=self.wait_s, poll_s=POLL_S, sleep=self.sleep
        )
        head = {"fileId": file.id, "name": file.name, "type": file.mime, "sensitivity": file.sensitivity}
        if answer.get("status") in READING_PENDING:
            return ToolOutcome(False, {**head, "error": "The file is still being read; ask again shortly."})
        text = reading_text(answer) if answer.get("status") == "done" else ""
        if not text:
            reason = _reason(answer, "it has no text to read, even by OCR")
            return ToolOutcome(False, {**head, "error": f"{file.name} could not be read: {reason}"})
        out: Json = {**head, "text": text[:TEXT_LIMIT]}
        if len(text) > TEXT_LIMIT:
            out["note"] = f"Cut at {TEXT_LIMIT} of {len(text)} characters."
        return ToolOutcome(True, out)

    async def _type(self, tenant: str, team: str, ref: str) -> Json | None:
        """The team's document type with this id, or the one named so."""
        try:
            return await self.documents.document_type(tenant, team, ref)
        except DocumentNotFound:
            pass
        named = [
            t
            for t in await self.documents.document_types(tenant, team)
            if str(t.get("name", "")).lower() == ref.lower()
        ]
        return named[0] if len(named) == 1 else None

    async def _fields(self, tenant: str, team: str, file: FileInfo, ref: str) -> ToolOutcome:
        if not ref:
            return ToolOutcome(False, {"error": "Name the document type to read the file as."})
        kind = await self._type(tenant, team, ref)
        if kind is None:
            return ToolOutcome(False, {"error": f"The team has no document type {ref}."})
        version = kind.get("latestVersion") or kind.get("version")
        # Keyed by the bytes and the type version: the same document read with the same type is one model call.
        started = await self.documents.extract(
            tenant,
            team,
            file.id,
            {"documentTypeId": kind["id"], **({"version": version} if version else {})},
            idempotency_key=f"file-tools:{file.digest}:{kind['id']}@{version}",
        )
        answer = await self._finished(tenant, team, started)
        head = {
            "fileId": file.id,
            "name": file.name,
            "sensitivity": file.sensitivity,
            "documentType": answer.get("documentType") or {"id": kind["id"]},
        }
        if answer.get("status") in READING:
            return ToolOutcome(False, {**head, "error": "The document is still being read; ask again shortly."})
        if answer.get("status") != "done":
            reason = _reason(answer, "it could not be read")
            return ToolOutcome(False, {**head, "error": f"{file.name} could not be read: {reason}"})
        return ToolOutcome(True, {**head, "outcome": answer.get("outcome"), "fields": answer.get("fields") or {}})
