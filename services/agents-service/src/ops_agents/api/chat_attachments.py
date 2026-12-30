"""What a chat turn gives the agent about the files attached to its thread. A file is files-service's (uploaded by
the console as `chat_attachment`, or any file of the team named by its id; a knowledge base's file only for a person
who may read knowledge), read as the person's team; its text is
the file's reading in documents-service, with OCR on auto so a scan is read, the same reading an agent's read_file tool
and a knowledge base use, so a file is read once whoever asks. Its pages go to the model whole, within the turn's
share of attached text. A file named on the message being sent that the team does not hold is a 404. Every other
problem (a file no longer in Files, one the scan has not cleared, one with no text) is told to the agent beside the
file's name and id, and, for a file on this message, to the person in the reply. The conversation records no
reference on the file, so a person can delete a file they attached; the message keeps its name and a later turn says
it is no longer in Files."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import cast

from ops_agent_kernel.types import AttachedFile
from ops_agents.activities import attachments
from ops_agents.graphs.common import READ_FILE
from ops_contracts.chat import ChatAttachment, ToolCall
from ops_documents_client import READING_PENDING, DocumentsClient, DocumentsRefused, reading_text
from ops_files_client import FileInfo, FileNotFound, FilesClient, FilesRefused, may_read, readable_by
from ops_identity import Principal, ServiceUnreachable
from ops_service_kit.errors import Forbidden, NotFound, ServiceUnavailable
from ops_service_kit.http import Json, JsonList
from ops_service_kit.narrow import field as json_field
from ops_service_kit.narrow import json_object

# How long a turn waits for documents-service to read a large file in the background before answering without it.
READ_WAIT_S = 20.0
GONE = "it is no longer in Files"
NOT_READABLE = "it is a knowledge base's file, which you may not read"
SCAN = {
    "pending": "the virus scan has not cleared it yet",
    "infected": "the virus scan quarantined it",
    "failed": "the virus scan could not check it",
}
NO_TEXT = "it has no text to read, even by OCR"
STILL_READING = "it is still being read; ask again in a moment"


@dataclass
class TurnFiles:
    """The thread's attachments as one turn reads them: what the agent is told about each file and the passages it
    may cite."""

    files: list[AttachedFile] = field(default_factory=list[AttachedFile])
    passages: list[Json] = field(default_factory=list[Json])


def told_at_the_end(turn: Json, calls: Sequence[ToolCall]) -> list[str]:
    """The sentences a reply ends with for the person: which of this message's files could not be read, and which file
    of the chat was not read whole. `turn` is the reply's stored input, so a retry of it says the same."""
    new = {json_field(a, "fileId", str, "") for a in _files(turn, "attachments")}
    files = [
        AttachedFile(
            json_field(f, "fileId", str, ""),
            json_field(f, "name", str, ""),
            unread=json_field(f, "unread", str),
            shown=json_field(f, "shown", int),
            length=json_field(f, "length", int),
        )
        for f in _files(turn, "attached_files")
    ]
    unread = [f"{f.name} could not be read: {f.unread}." for f in files if f.unread and f.file_id in new]
    return [*unread, *not_read_whole([f for f in files if f.length is not None], calls)]


def _files(turn: Json, key: str) -> list[Json]:
    return [json_object(f) for f in cast(JsonList, turn.get(key) or [])]


def not_read_whole(cut: Sequence[AttachedFile], calls: Sequence[ToolCall]) -> list[str]:
    """The sentence naming the `cut` files the reply did not read to their end, by what the turn was given of each and
    what the reply's own read_file calls answered; none when it read them all."""
    left: list[str] = []
    for f in cut:
        parts = [(0, f.shown or 0)]
        for call in calls:
            if call.name == READ_FILE and isinstance(call.output, dict) and call.output.get("fileId") == f.file_id:
                # The answer's own places: its text is recorded masked, so its length is not the file's.
                parts.append((json_field(call.output, "start", int, 0), json_field(call.output, "end", int, 0)))
        read = 0
        for begin, end in sorted(parts):
            read = max(read, end) if begin <= read else read
        if read < (f.length or 0):
            left.append(f.name)
    if not left:
        return []
    return [f"Only part of {', '.join(left)} was read; ask about a specific page or section for the rest."]


class ChatAttachmentReader:
    def __init__(
        self, files: FilesClient, documents: DocumentsClient, *, wait_s: float = READ_WAIT_S, ocr: str = "auto"
    ) -> None:
        """`ocr` is the OCR mode attachments are read with (settings.attachments_ocr): auto reads scans."""
        self.files, self.documents, self.wait_s, self.ocr = files, documents, wait_s, ocr

    async def read(
        self,
        tenant: str,
        team: str,
        *,
        asked: list[ChatAttachment],
        earlier: list[ChatAttachment],
        person: Principal,
    ) -> TurnFiles:
        """Files are fetched with this service's token, so a knowledge base's file is read only for a `person` who
        may read knowledge, as knowledge search asks: an id from a citation is no way around it."""
        out, budget = TurnFiles(), attachments.TURN_TEXT_CHARS
        new = {a.file_id for a in asked}
        # This message's files first: they are what the person is asking about, so they get the turn's text first.
        named = {a.file_id: a for a in [*asked, *earlier] if a.file_id}
        for file_id, given in named.items():
            found = await self._file(tenant, team, file_id, required=file_id in new, person=person)
            if isinstance(found, str):
                out.files.append(AttachedFile(file_id, given.name, unread=found))
                continue
            read = await self._reading(tenant, team, found, wait_s=self.wait_s)
            if isinstance(read, str):
                out.files.append(AttachedFile(file_id, found.name, unread=read))
                continue
            found_passages, was_cut = attachments.passages(found.name, file_id, attachments.pages_of(read), budget)
            shown = sum(len(p.text) for p in found_passages)
            budget -= shown
            whole = AttachedFile(file_id, found.name)
            out.files.append(replace(whole, shown=shown, length=len(reading_text(read))) if was_cut else whole)
            out.passages.extend(
                {"documentId": p.document_id, "title": p.title, "section": p.section, "page": p.page, "text": p.text}
                for p in found_passages
            )
        return out

    async def listed(self, tenant: str, team: str, file_ids: Iterable[str], *, person: Principal) -> list[Json]:
        """Each attached file `person` may read, with its name, its kind and how many characters its text has, or why
        it has none now. A file they may not read, or one the team no longer holds, is left out unsaid."""
        out: list[Json] = []
        for file_id in dict.fromkeys(file_ids):
            try:
                file = await self.files.get(tenant, team, file_id)
            except FileNotFound:
                continue
            except (FilesRefused, ServiceUnreachable) as e:
                raise ServiceUnavailable("The files of this chat cannot be listed right now.") from e
            if not may_read(person, file, team=team):
                continue
            # The turn asked for each file's text before it began, so what is still being read now is said so.
            read = SCAN.get(file.scan.status) or await self._reading(tenant, team, file, wait_s=0)
            length: Json = {"unread": read} if isinstance(read, str) else {"characters": len(reading_text(read))}
            out.append({"fileId": file.id, "name": file.name, "type": file.mime, **length})
        return out

    async def _file(self, tenant: str, team: str, file_id: str, *, required: bool, person: Principal) -> FileInfo | str:
        """The team's file, or why it cannot be read; a file named on this message that the team lacks is a 404, and
        a knowledge file the person may not read a 403. An earlier one is told as unread, so the conversation goes on
        after a file it held joins a knowledge base."""
        try:
            found = await self.files.get(tenant, team, file_id)
        except FileNotFound as e:
            if required:
                raise NotFound(f"Attachment {file_id}") from e
            return GONE
        except (FilesRefused, ServiceUnreachable) as e:
            raise ServiceUnavailable("Files cannot be reached, so the attached files cannot be read.") from e
        try:
            readable_by(person, found, team=team)
        except Forbidden:
            if required:
                raise
            return NOT_READABLE
        return found if found.scan.status == "clean" else SCAN[found.scan.status]

    async def _reading(self, tenant: str, team: str, file: FileInfo, *, wait_s: float) -> Json | str:
        """The file's finished reading, which holds text, or why there is none."""
        try:
            read = await self.documents.reading(tenant, team, file.id, ocr=self.ocr, wait_s=wait_s)
        except DocumentsRefused as e:
            return e.message.rstrip(".")
        except ServiceUnreachable:
            return "the document reader cannot be reached"
        status = read.get("status")
        if status in READING_PENDING:
            return STILL_READING
        if status != "done":
            error = json_object(read.get("error"))
            return str(error.get("message") or "the document reader could not read it").rstrip(".")
        return read if attachments.pages_of(read) else NO_TEXT
