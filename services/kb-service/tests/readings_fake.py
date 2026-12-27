"""documents-service's readings as kb-service asks for them, made in this process by the one reader
(ops_ingest.reading) from the bytes the source's file store holds, so a sync test splits the reading a real
documents-service would give. Each file and OCR mode is read once and kept, as documents-service keeps it; `pending`
answers a file's next asks as still reading, and `down` as documents-service out of reach. `fail_in_background` ends a
file's reading failed as documents-service's queue does; asking for it again then queues it afresh, as there."""

from __future__ import annotations

from typing import Any

from ops_identity import ServiceUnreachable
from ops_ingest.parsers.ocr import WordOcr
from ops_ingest.reading import ReadingError, ReadingSettings, read
from ops_kb.files import FileIntake


class NoWords:
    """OCR that finds no words, so a scanned page is a drawing whether or not Tesseract is installed here."""

    def image_to_words(self, image: object) -> list[Any]:
        del image
        return []


class LocalReadings:
    def __init__(self, intake: FileIntake, *, engine: WordOcr | None = None) -> None:
        self.intake, self.engine = intake, engine
        self.pending: dict[str, int] = {}
        self.down = False
        # Each time a file's bytes were read, by file id: a second ask for a kept reading reads nothing.
        self.reads: list[str] = []
        self.kept: dict[tuple[str, str], dict[str, Any]] = {}
        # Pages documents-service's picture reading describes, by page number: a page read with no text becomes the
        # model's description, as documents-service stores it.
        self.described: dict[int, str] = {}
        # Each ask for a reading (documents-service's POST), by file id; reading it as it is asks nothing.
        self.asks: list[str] = []

    def fail_in_background(self, file_id: str, code: str, message: str) -> None:
        """The file's background reading ends failed with the reader's code and message."""
        for f, ocr in [k for k in self.kept if k[0] == file_id]:
            head = {"fileId": file_id, "readerVersion": "reading-1", "settings": {"ocr": ocr, "language": "eng"}}
            self.kept[(f, ocr)] = {**head, "status": "failed", "error": {"code": code, "message": message}}
        self.pending.pop(file_id, None)

    async def reading(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        del pictures
        if self.down:
            raise ServiceUnreachable("documents-service did not answer")
        self.asks.append(file_id)
        head = {"fileId": file_id, "readerVersion": "reading-1", "settings": {"ocr": ocr, "language": "eng"}}
        if self.pending.get(file_id):
            self.pending[file_id] -= 1
            self.kept[(file_id, ocr)] = {**head, "status": "reading"}
            return self.kept[(file_id, ocr)]
        if (kept := self.kept.get((file_id, ocr))) and kept["status"] == "failed":
            self.kept[(file_id, ocr)] = {**head, "status": "queued"}
            return self.kept[(file_id, ocr)]
        if (kept := self.kept.get((file_id, ocr))) and kept["status"] == "done":
            return kept
        return await self._made(tenant, team, file_id, ocr=ocr)

    async def reading_now(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        """The reading as it is, never asked for: `none` when nobody asked, a failed one stays failed, and one asked
        for while pending is made once nothing is pending any more."""
        del pictures
        if self.down:
            raise ServiceUnreachable("documents-service did not answer")
        head = {"fileId": file_id, "readerVersion": "reading-1", "settings": {"ocr": ocr, "language": "eng"}}
        kept = self.kept.get((file_id, ocr))
        if kept is None:
            return {**head, "status": "none"}
        if kept["status"] in ("reading", "queued") and not self.pending.get(file_id):
            return await self._made(tenant, team, file_id, ocr=ocr)
        return kept

    async def _made(self, tenant: str, team: str, file_id: str, *, ocr: str) -> dict[str, Any]:
        head = {"fileId": file_id, "readerVersion": "reading-1", "settings": {"ocr": ocr, "language": "eng"}}
        name, mime, data = await self.intake.read(tenant, team, file_id)
        self.reads.append(file_id)
        try:
            made = read(data, filename=name, mime_type=mime, settings=ReadingSettings(ocr=ocr), ocr_engine=self.engine)  # pyright: ignore[reportArgumentType]
        except ReadingError as e:
            return {**head, "status": "failed", "error": {"code": e.code, "message": str(e)}}
        pages = [p.model_dump(mode="json", by_alias=True) for p in made.pages]
        for page in pages:
            if page["source"] == "none" and (said := self.described.get(page["number"])):
                block = {"id": f"p{page['number']}.m0", "kind": "paragraph", "text": said, "readBy": "model",
                         "box": [0.0, 0.0, 1.0, 1.0], "order": 0}  # fmt: skip
                page.update(source="model", text=said, blocks=[block], unreadReason=None)
        answer = {
            **head,
            "status": "done",
            "readerVersion": made.reader_version,
            "facts": made.facts.model_dump(mode="json", by_alias=True),
            "pages": pages,
        }
        self.kept[(file_id, ocr)] = answer
        return answer
