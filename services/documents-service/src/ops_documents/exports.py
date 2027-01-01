# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""/v1/written: the Word, PowerPoint and PDF files made from a written item. A signed-in person starts a job,
reads how it goes and cancels it; the made file is fetched from files-service. A PDF is the Word file, or a deck's
PowerPoint file, drawn by the converter worker, and is offered where one is set up.

The job reads the document as the person who asked, over Files' routes and with a 60-second token platform-service
signs when the bytes are read, never from the files tables and never for anyone a request names."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Annotated, Literal, cast
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, Header, Path, Query
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, Field

from ops_contracts import pieces as p
from ops_contracts import stored
from ops_contracts.pieces import ExportFormat
from ops_document_model.places import ToFill, flat
from ops_document_model.slide_layouts import Layout, layouts
from ops_documents import word, word_process
from ops_documents.job_runner import JobRunner
from ops_documents.renditions import BUSY, REFUSED, Converter, ConverterBusy, ConverterError
from ops_documents.store.exports import EXPORT, ExportRow, ExportsStore
from ops_files_client import FileNotFound, FileNotReady, FilesClient, FilesRefused, WrittenItem, readable_by
from ops_identity import ActingForTokens, CurrentPrincipal, Principal, principal_of
from ops_identity.acting_for import person_of
from ops_service_kit.errors import Conflict, Forbidden, NotFound, Unprocessable
from ops_service_kit.http import Envelope, In, Json, Out, ok
from ops_service_kit.ids import new_id
from ops_service_kit.logging import get_logger
from ops_store import isolation
from ops_store.jobs import DONE, FAILED, Job

log = get_logger("ops_documents.exports")

# The largest file files-service keeps (written_export_routes.MAX_MADE_BYTES).
MAX_FILE_BYTES = 50 * 1024 * 1024
# A job whose services stay unreachable is given up after this many tries.
TRIES = 3

_NO_CONTROL = r"^[^\x00-\x1f\x7f]*$"
ItemId = Annotated[str, Path(pattern=_NO_CONTROL)]
_Version = Annotated[int, Field(ge=1, le=2_147_483_647)]

ExportStatus = Literal["preparing", "checking", "ready", "failed", "cancelled"]


@cache
def _zones() -> frozenset[str]:
    """The names this machine knows. Listing them walks its zone files, so it is done once."""
    return frozenset(available_timezones())


def _zone(name: str) -> str:
    if name not in _zones():
        raise ValueError("Not a time zone name, such as America/New_York.")
    return name


class ExportError(Out):
    code: str
    message: str


class Export(Out):
    """One job that makes a file from one version of an item."""

    export_id: str
    status: ExportStatus
    # Percent of the making done.
    progress: int
    format: ExportFormat
    version: int
    # The item has moved on since this version.
    newer_exists: bool
    # Bytes of the made file, once there is one.
    size: int | None = None
    error: ExportError | None = None


class FormatChoice(Out):
    format: ExportFormat
    available: bool
    code: str | None = None
    reason: str | None = None


class ExportChoices(Out):
    formats: list[FormatChoice]
    exports: list[Export]
    # What is left to fill in the version asked, as files-service answers it on a read.
    to_fill: ToFill


class Layouts(Out):
    data: list[Layout]


def _labels(info: Mapping[str, Json]) -> dict[str, str]:
    return {name: str(known.get("label") or name) for name, known in info.items()}


class ExportIn(In):
    format: ExportFormat
    # Left out, the newest version.
    version: _Version | None = None
    # The person's, for the day the file prints. Left out, the UTC day.
    time_zone: Annotated[str, Field(max_length=64), AfterValidator(_zone)] | None = None


_FORMATS = [
    FormatChoice(format="docx", available=True),
    FormatChoice(format="pptx", available=True),
]
_NO_CONVERTER = "PDF files are not set up here."
# What each made format is called and served as.
_MADE = {
    "docx": ("Word", word.MIME),
    "pptx": ("PowerPoint", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    "pdf": ("PDF", "application/pdf"),
}
# The worker's answer when it stopped a conversion that took too long; the same file would take as long again.
_TOO_SLOW = 504
_GONE = "The document is gone or you may no longer download it."


def _formats(kind: str, *, pdf: bool) -> list[FormatChoice]:
    as_pdf = FormatChoice(format="pdf", available=True)
    if not pdf:
        as_pdf = FormatChoice(format="pdf", available=False, code="format_unavailable", reason=_NO_CONVERTER)
    if kind != "deck":
        return [*_FORMATS, as_pdf]
    word_too = FormatChoice(
        format="docx", available=False, code="format_unavailable", reason="Slides are made as PowerPoint."
    )
    return [word_too, *_FORMATS[1:], as_pdf]


class Refused(Exception):
    """Why a job ends with no file."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Exports:
    store: ExportsStore
    files: FilesClient
    # A new holder each time: a token is asked for when it is used, so someone who has left the team gets none.
    tokens: Callable[[], ActingForTokens]
    jobs: Callable[[], JobRunner]
    # Draws the made file as a PDF; None where no worker is set up.
    converter: Converter | None = None
    keep_days: int = 30
    draw_seconds: float = 60
    draw_memory: int = 256 * 1024 * 1024
    clock: Callable[[], datetime] = field(default=_now)
    # One file is made at a time: each holds its pictures, the file and a drawing process.
    _making: asyncio.Lock = field(default_factory=asyncio.Lock)

    def register(self) -> None:
        self.jobs().register(EXPORT, self.run)

    def _kept_since(self) -> datetime:
        return self.clock() - timedelta(days=self.keep_days)

    # ── the person's routes ──

    async def _acting(self, who: Principal) -> str:
        return await self.tokens().token(tenant_id=who.tenant_id, email=who.email, team_id=who.team_id or "")

    async def _read(self, who: Principal, item_id: str, token: str, version: int | None = None) -> WrittenItem:
        """The item as this person, which files-service gives its maker alone."""
        try:
            return await self.files.read_written(
                who.tenant_id, who.team_id or "", item_id, acting_for=token, version=version
            )
        except FileNotFound as e:
            missing = NotFound("There is no such version." if e.code == "version_not_found" else "No such document.")
            missing.code = e.code if e.code == "version_not_found" else missing.code
            raise missing from e
        except FilesRefused as e:
            if e.status != 403:
                raise
            raise Forbidden("Your role does not include documents.", code="role_required") from e

    async def _scans(
        self, who: Principal, item_id: str, token: str, jobs: list[ExportRow]
    ) -> tuple[int, dict[str, Json]]:
        ids = [job.id for job in jobs]
        found = await self.files.export_scans(who.tenant_id, who.team_id or "", item_id, ids, acting_for=token)
        return cast(int, found["version"]), {str(x["exportId"]): x for x in cast("list[Json]", found["data"])}

    def _shown(self, row: ExportRow, newest: int, scan: Json | None) -> Export:
        status: ExportStatus = row.status
        error = None
        if row.error_code is not None:
            error = ExportError(code=row.error_code, message=row.error_message or "")
        if row.status == "checking":
            state = None if scan is None else str(scan["scanStatus"])
            if state == "clean":
                status = "ready"
            elif state == "infected":
                status = "failed"
                error = ExportError(code="scan_failed", message="The made file did not pass the virus check.")
            elif state != "pending":
                status = "failed"
                error = ExportError(code="interrupted", message="The made file could not be checked. Try again.")
        return Export(
            export_id=row.id,
            status=status,
            progress=row.progress,
            format=cast("ExportFormat", row.format),
            version=row.version,
            newer_exists=newest > row.version,
            size=None if scan is None else cast(int, scan["size"]),
            error=error,
        )

    async def _ended(self, row: ExportRow) -> ExportRow:
        """A job given up by the queue, its worker lost too often, never wrote its own end."""
        if row.status != "preparing" or not await self.store.job_failed(row.id):
            return row
        # Written, or the row still counts as being made and no other can be started.
        await self._fail(row, Refused("interrupted", "The file could not be made. Try again."))
        return await self.store.get(row.id) or row

    async def _job_of(self, who: Principal, item_id: str, export_id: str) -> ExportRow:
        row = await self.store.get(export_id)
        if row is None or (row.item_id, row.requested_by) != (item_id, who.sub) or row.created_at < self._kept_since():
            raise NotFound("There is no such download.")
        return row

    async def choices(self, who: Principal, item_id: str, version: int | None) -> ExportChoices:
        token = await self._acting(who)
        item = await self._read(who, item_id, token, version)
        found = await self.store.of_item(item_id, who.sub, self._kept_since())
        newest, scans = await self._scans(who, item_id, token, found)
        shown = [self._shown(await self._ended(r), newest, scans.get(r.id)) for r in found]
        return ExportChoices(
            formats=_formats(item.kind, pdf=self.converter is not None),
            exports=shown,
            to_fill=ToFill.model_validate(item.to_fill),
        )

    async def one(self, who: Principal, item_id: str, export_id: str) -> Export:
        token = await self._acting(who)
        await self._read(who, item_id, token)
        row = await self._job_of(who, item_id, export_id)
        newest, scans = await self._scans(who, item_id, token, [row])
        return self._shown(await self._ended(row), newest, scans.get(row.id))

    async def cancel(self, who: Principal, item_id: str, export_id: str) -> Export:
        await self.one(who, item_id, export_id)
        await self.store.move(export_id, at=self.clock(), to="cancelled")
        return await self.one(who, item_id, export_id)

    async def start(self, who: Principal, item_id: str, body: ExportIn, key: str | None) -> Export:
        if body.format not in _MADE:
            raise Unprocessable("Only a Word, PowerPoint or PDF file can be made.", code="format_unavailable")
        hashed = None if key is None else hashlib.sha256(key.encode()).hexdigest()
        if hashed is not None and (held := await self.store.by_key(who.sub, hashed)):
            return await self._again(who, held, item_id, body)
        token = await self._acting(who)
        item = await self._read(who, item_id, token, body.version)
        offered = _formats(item.kind, pdf=self.converter is not None)
        wanted = next(x for x in offered if x.format == body.format)
        if not wanted.available:
            raise Unprocessable(wanted.reason or "", code="format_unavailable")
        if not item.pieces:
            raise Unprocessable("There is nothing in this document to download.", code="empty_document")
        version = body.version or item.version
        # A second press while the first is still making the same file gets that job.
        for other in await self.store.of_item(item_id, who.sub, self._kept_since()):
            same = (other.format, other.version, other.status) == (body.format, version, "preparing")
            if same and (await self._ended(other)).status == "preparing":
                return await self.one(who, item_id, other.id)
        await self.files.close_written_version(who.tenant_id, who.team_id or "", item_id, version, acting_for=token)
        export_id, now = new_id("exp"), self.clock()
        row = ExportRow(
            id=export_id,
            team=who.team_id or "",
            item_id=item_id,
            requested_by=who.sub,
            requester_email=who.email,
            format=body.format,
            version=version,
            status="preparing",
            progress=0,
            error_code=None,
            error_message=None,
            time_zone=body.time_zone,
            key_hash=hashed or export_id,
            created_at=now,
            updated_at=now,
        )
        if not await self.store.create(row, before=self._kept_since()):
            # A concurrent request made it first: with the same key, or the same file under another.
            if held := await self.store.by_key(who.sub, row.key_hash):
                return await self._again(who, held, item_id, body)
            found = await self.store.of_item(item_id, who.sub, self._kept_since())
            same_file = [r for r in found if (r.format, r.version) == (body.format, version)]
            # The one being made, ahead of a newer one that failed.
            first = next(iter(sorted(same_file, key=lambda r: r.status != "preparing")), None)
            if first is None:
                raise Conflict("Another download was just cancelled. Try again.", code="conflict")
            return await self.one(who, item_id, first.id)
        answer = await self.one(who, item_id, export_id)
        await self.jobs().pump()
        return answer

    async def _again(self, who: Principal, held: ExportRow, item_id: str, body: ExportIn) -> Export:
        """The job an Idempotency-Key already started, for the same request only."""
        same = (held.item_id, held.format, held.time_zone) == (item_id, body.format, body.time_zone)
        if not same or body.version not in (None, held.version):
            raise Conflict("This Idempotency-Key was used for a different request.", code="conflict")
        return await self.one(who, item_id, held.id)

    # ── the job ──

    async def run(self, job: Job) -> None:
        # Waiting here keeps the job's lease, which its runner renews, and reads nothing yet.
        async with self._making:
            await self._run(job)

    async def _run(self, job: Job) -> None:
        jobs = self.jobs().jobs
        with isolation.scope(job.tenant_id, job.team):
            row = await self.store.get(job.key)
            if row is None or row.status != "preparing":
                await jobs.finish(job, DONE)
                return
            try:
                await self._make(job.tenant_id, row)
            except Refused as e:
                await self._fail(row, e)
                await jobs.finish(job, FAILED, e.code)
                return
            except Exception as e:
                if job.attempts < TRIES:
                    raise
                log.warning("export_gave_up", export=row.id, error=type(e).__name__)
                await self._fail(row, Refused("interrupted", "The file could not be made. Try again."))
                await jobs.finish(job, FAILED, type(e).__name__)
                return
            await jobs.finish(job, DONE)

    async def _fail(self, row: ExportRow, why: Refused) -> None:
        await self.store.move(row.id, at=self.clock(), to="failed", error=(why.code, why.message))

    async def _token_for(self, tenant: str, row: ExportRow) -> tuple[str, Principal]:
        """A token for the person stored on the job, and who it says they are."""
        try:
            token = await self.tokens().token(tenant_id=tenant, email=row.requester_email, team_id=row.team)
        except Forbidden as e:
            raise Refused("not_in_team", "You are no longer in this team, so the file was not made.") from e
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        named = person_of(claims, service="service:documents", tenant_id=tenant, team_id=row.team)
        if named.sub != row.requested_by:
            raise Refused("forbidden", "The person who asked could not be confirmed, so the file was not made.")
        return token, principal_of(named, tenant)

    async def _make(self, tenant: str, row: ExportRow) -> None:
        token, person = await self._token_for(tenant, row)
        program, mime = _MADE[row.format]
        try:
            item = await self.files.read_written(tenant, row.team, row.item_id, acting_for=token, version=row.version)
        except FilesRefused as e:
            raise Refused("forbidden", _GONE) from e
        pieces = stored.read(item.pieces).pieces
        page = p.PageSettings.model_validate(item.page or {})
        zones = [page.header, page.footer]
        if page.different_first_page:
            zones += [zone for zone in (page.first_header, page.first_footer) if zone is not None]
        shown = [piece.file_id for piece in flat(pieces) if isinstance(piece, p.Image)]
        shown += [file_id for piece in pieces if isinstance(piece, p.Cover) for file_id in piece.pictures()]
        shown += [file_id for zone in zones for file_id in zone.pictures()]
        pictures: dict[str, bytes] = {}
        for file_id in dict.fromkeys(shown):
            pictures[file_id] = await self._picture(tenant, row, file_id, token, person)
            # Stopped here, so that no more than one picture past the limit is ever held.
            if sum(map(len, pictures.values())) > MAX_FILE_BYTES:
                raise Refused("item_too_large", "This document is too large to download.")
        try:
            zone = ZoneInfo(row.time_zone) if row.time_zone else UTC
            saved = None if item.updated_at is None else item.updated_at.astimezone(zone).date()
            drawn = word.Drawn(
                item.title,
                row.version,
                pieces,
                page,
                pictures,
                saved,
                item.fields,
                _labels(item.field_info),
                item.theme,
            )
            office = row.format
            if office == "pdf":
                office = "pptx" if item.kind == "deck" else "docx"
            data = await word_process.draw(
                drawn, seconds=self.draw_seconds, memory=self.draw_memory, file_format=office
            )
        except word_process.OverLimit as e:
            raise Refused("item_too_large", "This document is too large to download.") from e
        except word.BadPicture as e:
            named = _called(e.args[0], pieces, zones)
            raise Refused("bad_picture", f"{named} cannot be put in a {program} file.") from e
        if row.format == "pdf":
            data = await self._as_pdf(data, f"document.{office}")
        if len(data) > MAX_FILE_BYTES:
            raise Refused("item_too_large", "The file would be too large to keep.")
        current = await self.store.get(row.id)
        if current is None or current.status != "preparing":
            return
        # Asked again: drawing may have outlasted the first token, and the person may have left meanwhile.
        token, _ = await self._token_for(tenant, row)
        try:
            await self.files.keep_export(
                tenant,
                row.team,
                row.item_id,
                row.id,
                data,
                acting_for=token,
                file_format=row.format,
                version=row.version,
                mime=mime,
            )
        except FilesRefused as e:
            raise Refused("forbidden", _GONE) from e
        await self.store.move(row.id, at=self.clock(), to="checking", progress=100)

    async def _as_pdf(self, data: bytes, name: str) -> bytes:
        """The made file drawn by the converter worker. A worker that is out of reach raises on, and the job is tried
        again; one that is busy is asked again here, so that the file is not drawn anew."""
        if self.converter is None:
            raise Refused("format_unavailable", _NO_CONVERTER)
        for tries in range(1, TRIES + 1):
            try:
                return await self.converter.to_pdf(data, name=name)
            except ConverterError as e:
                if e.status in (413, _TOO_SLOW):
                    raise Refused("item_too_large", "This document is too large to download as a PDF.") from e
                if e.status in REFUSED:
                    raise Refused("pdf_failed", "This document could not be made into a PDF.") from e
                if e.status != BUSY or tries == TRIES:
                    raise
                await asyncio.sleep(ConverterBusy(str(e), retry_after=e.retry_after).wait_s(tries))
        raise AssertionError("the last try returns or raises")

    async def _picture(self, tenant: str, row: ExportRow, file_id: str, token: str, person: Principal) -> bytes:
        """A picture's bytes, asked for again as this person: a file may have changed hands since it was put in."""
        try:
            try:
                info = await self.files.get(tenant, row.team, file_id)
            except FileNotFound:
                # A private picture, which only the call naming its owner opens, or a file that is gone.
                pass
            else:
                readable_by(person, info, team=row.team)
            return await self.files.read_picture(tenant, row.team, file_id, acting_for=token)
        except (FileNotFound, FileNotReady, Forbidden) as e:
            raise Refused("bad_picture", "A picture in the document can no longer be read.") from e


def _called(file_id: str, pieces: Sequence[p.Piece], zones: Sequence[p.Zone]) -> str:
    """What the person knows the picture by: its description, or where on the cover it stands."""
    lines = [line for zone in zones for line in (*zone.left, *zone.center, *zone.right)]
    alts = [x.alt for x in flat(pieces) if isinstance(x, p.Image) and x.file_id == file_id and x.alt]
    shown = (run for line in lines for run in line if isinstance(run, p.ZonePicture))
    alts += [run.alt for run in shown if run.file_id == file_id and run.alt]
    if alts:
        return f'The picture "{alts[0][:100]}"'
    for cover in (x for x in pieces if isinstance(x, p.Cover)):
        if file_id in cover.pictures():
            return "The logo on the cover" if file_id == cover.logo_file_id else "The picture on the cover"
    return "A picture in the document"


def exports_router(exports: Exports | None) -> APIRouter:
    router = APIRouter(prefix="/v1/written", tags=["written"])

    def of(who: Principal) -> Exports:
        # An API key, a workflow step, a schedule and a call for nobody are not a signed-in person.
        if who.kind != "person":
            raise Forbidden("A download is started by a signed-in person.", code="role_required")
        assert exports is not None, "documents-service is built with its download jobs"
        return exports

    @router.get("/layouts", name="list_layouts", response_model=Envelope[Layouts])
    async def list_layouts(_who: CurrentPrincipal) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The layouts a slide may have: each place in percent of the slide, the kinds it takes and how much."""
        found = Layouts(data=list(layouts().values()))
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.get("/{item_id}/exports", name="list_exports", response_model=Envelope[ExportChoices])
    async def list_exports(  # pyright: ignore[reportUnusedFunction]
        item_id: ItemId, who: CurrentPrincipal, version: Annotated[int | None, Query(ge=1)] = None
    ) -> JSONResponse:
        """The formats a version can be made into, and the files already asked for, newest first."""
        found = await of(who).choices(who, item_id, version)
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.post("/{item_id}/exports", name="start_export", status_code=202, response_model=Envelope[Export])
    async def start_export(  # pyright: ignore[reportUnusedFunction]
        item_id: ItemId,
        body: ExportIn,
        who: CurrentPrincipal,
        idempotency_key: Annotated[str | None, Header(max_length=200)] = None,
    ) -> JSONResponse:
        """Starts making a file; the version is closed to further changes. `Idempotency-Key` makes a repeat answer the
        first job."""
        made = await of(who).start(who, item_id, body, idempotency_key)
        return ok(made.model_dump(mode="json", by_alias=True), 202)

    @router.get("/{item_id}/exports/{export_id}", name="get_export", response_model=Envelope[Export])
    async def get_export(item_id: ItemId, export_id: ItemId, who: CurrentPrincipal) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """One job."""
        found = await of(who).one(who, item_id, export_id)
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.delete("/{item_id}/exports/{export_id}", name="cancel_export", response_model=Envelope[Export])
    async def cancel_export(item_id: ItemId, export_id: ItemId, who: CurrentPrincipal) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Cancels a job that is still making its file."""
        found = await of(who).cancel(who, item_id, export_id)
        return ok(found.model_dump(mode="json", by_alias=True))

    return router
