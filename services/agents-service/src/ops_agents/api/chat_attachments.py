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

from collections.abc import Sequence
from dataclasses import dataclass, field

from ops_agent_kernel.types import AttachedFile
from ops_agents.activities import attachments
from ops_contracts.chat import ChatAttachment
from ops_documents_client import READING_PENDING, DocumentsClient, DocumentsRefused
from ops_files_client import FileInfo, FileNotFound, FilesClient, FilesRefused, readable_by
from ops_identity import Principal, ServiceUnreachable
from ops_service_kit.errors import Forbidden, NotFound, ServiceUnavailable, Unprocessable
from ops_service_kit.http import Json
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


# How many files a client offers for one message where the installation sets no number.
FILES_OFFERED = 50


def require_room(attachments: Sequence[ChatAttachment] | None, most: int | None) -> None:
    """Refuses a message, or a chat started with files, that names more files than the installation set
    (settings.chat_files_per_message); with no number set any number is taken. Every way a chat takes files in asks it
    before anything is saved."""
    sent = len(attachments or [])
    if most is not None and sent > most:
        raise Unprocessable(
            f"A message takes up to {most} files, and this one has {sent}. Send the rest with another message.",
            code="too_many_files",
            details={"limit": most, "sent": sent},
        )


@dataclass
class TurnFiles:
    """The thread's attachments as one turn reads them: what the agent is told about each file, the passages it may
    cite, and the sentences the reply ends with for the person."""

    files: list[AttachedFile] = field(default_factory=list[AttachedFile])
    passages: list[Json] = field(default_factory=list[Json])
    notes: list[str] = field(default_factory=list[str])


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
        out, budget, cut = TurnFiles(), attachments.TURN_TEXT_CHARS, list[str]()
        new = {a.file_id for a in asked}
        # This message's files first: they are what the person is asking about, so they get the turn's text first.
        named = {a.file_id: a for a in [*asked, *earlier] if a.file_id}
        for file_id, given in named.items():
            found = await self._file(tenant, team, file_id, required=file_id in new, person=person)
            if isinstance(found, str):
                out.files.append(AttachedFile(file_id, given.name, unread=found))
                continue
            unread, pages = await self._text(tenant, team, found)
            out.files.append(AttachedFile(file_id, found.name, unread=unread))
            if unread:
                if file_id in new:
                    out.notes.append(f"{found.name} could not be read: {unread}.")
                continue
            found_passages, was_cut = attachments.passages(found.name, file_id, pages, budget)
            budget -= sum(len(p.text) for p in found_passages)
            out.passages.extend(
                {"documentId": p.document_id, "title": p.title, "section": p.section, "page": p.page, "text": p.text}
                for p in found_passages
            )
            if was_cut:
                cut.append(found.name)
        if cut:
            out.notes.append(
                f"Only part of {', '.join(cut)} was read; ask about a specific page or section for the rest."
            )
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

    async def _text(self, tenant: str, team: str, file: FileInfo) -> tuple[str | None, list[attachments.Page]]:
        try:
            read = await self.documents.reading(tenant, team, file.id, ocr=self.ocr, wait_s=self.wait_s)
        except DocumentsRefused as e:
            return e.message.rstrip("."), []
        except ServiceUnreachable:
            return "the document reader cannot be reached", []
        status = read.get("status")
        if status in READING_PENDING:
            return STILL_READING, []
        if status != "done":
            error = json_object(read.get("error"))
            return str(error.get("message") or "the document reader could not read it").rstrip("."), []
        pages = attachments.pages_of(read)
        return (None, pages) if pages else (NO_TEXT, [])
