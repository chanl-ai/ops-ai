# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The hosted files-service's use cases: every file is held to the caller's tenant and team, and its bytes move on the
storage adapter's async byte path (obstore).

The tenant always comes from the caller's token and the team from the token or, for a service, from the platform
record it acts for; never from a request body. A file in another tenant or team is reported missing, so a caller
cannot learn that the id exists. `FileService` stays the sync library for in-process callers until they move here.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import uuid
from collections.abc import AsyncIterable, AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Literal, cast, get_args

from pydantic import BaseModel

from ops_access import can
from ops_files.models import (
    BulkResult,
    CompletedUpload,
    DownloadLink,
    FileData,
    FileDataIn,
    FileDetail,
    FileList,
    FilePurpose,
    FileReference,
    FileReferenceType,
    FileRetention,
    FileScan,
    FileSensitivity,
    FileSource,
    FileVersion,
    LegalHold,
    ReadRequest,
    ReadRequestIn,
    RetentionClass,
    ScanStatus,
    Skipped,
    StorageBackendName,
    StorageLocation,
    UploadLimits,
    UploadRequest,
    UploadTicket,
)
from ops_files.models import (
    FileRow as FileListRow,
)
from ops_files.scanning import Scanner, ScanResult
from ops_files.service import (
    DeleteNotAllowedError,
    DeleteRefusedError,
    DigestMismatchError,
    DownloadTtlError,
    EditNotAllowedError,
    FileHeldError,
    FileMissingError,
    FileReferencedError,
    FileRetainedError,
    FilesConfig,
    FilesError,
    InvalidUploadError,
    NotDownloadableError,
    NotScannedError,
    QuarantinedError,
    SizeMismatchError,
    TypeNotAllowedError,
    UploadMissingError,
    UploadStateError,
    UploadVerificationError,
    check_limits,
    check_type,
    default_class,
    display_name,
    retain_until,
)
from ops_files.sniffing import SNIFF_BYTES, prove
from ops_files.store import (
    AsyncEngine,
    FileChange,
    FileDeletedPayload,
    FileRow,
    FilesStore,
    HoldRow,
    ListedFile,
    NewReadRequest,
    NewReference,
    NewUpload,
    NewVersion,
    ReadRequestedPayload,
    ReadRequestRow,
    ReadRequestsStore,
    SourceFile,
    SourceVersion,
    UploadClaim,
    UploadCompleted,
)
from ops_files.store.files import EXPORT_PURPOSE, PICTURE_PURPOSE, ROWS, WRITTEN_PURPOSE, MadeRow, Written
from ops_service_kit.http import Json, OptionsPage, Pagination, options_page, options_window
from ops_service_kit.listing import ListParams
from ops_storage.base import ObjectExistsError, StreamingObjectStore
from ops_store import isolation
from ops_store.listing import ListPage

if TYPE_CHECKING:
    from ops_files.settings import StorageSettings
    from ops_identity import Principal

_TEAM = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_REF_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

# off: development only, files are clean at completion (files 5.3.1). inline: the configured scanner reads the bytes
# at completion. hook: files stay pending until a scanner posts its result to the scan-results route.
ScanningMode = Literal["off", "inline", "hook"]

# The purpose of a file a document type is tested against; it gives way to any other on dedupe.
SAMPLE_PURPOSE = "document_type_sample"


# Suggested from purpose until a person confirms it (files 5.5.1).
# Least to most protected; bytes stored again at a stricter level raise the kept file to it on dedupe.
LEVELS = ("public", "internal", "confidential", "restricted")
_SENSITIVITY: dict[str, str] = {
    "evidence_bundle": "restricted",
    "export": "restricted",
    "case_attachment": "confidential",
    "document_type_sample": "confidential",
    "email_body": "confidential",
    # A watched folder is often a finance or claims library; a person lowers it once they look.
    "source_file": "confidential",
    "chat_attachment": "confidential",
    PICTURE_PURPOSE: "confidential",
    "knowledge_source": "internal",
    "avatar": "public",
}


class HoldRefusedError(Exception):
    """Placing or releasing a hold needs an admin of the file's team; `app` answers 403."""


class IdempotencyConflictError(UploadStateError):
    """An Idempotency-Key reused with a different request, or for a file that has been deleted; answered 409 with
    `details`, what the caller may know of the file their key made."""

    def __init__(self, message: str, *, details: Json | None = None) -> None:
        super().__init__(message)
        self.details = details


class ReasonRequiredError(InvalidUploadError):
    """A hold placed or released without a reason (files 5.6.4)."""


@dataclass(frozen=True)
class Who:
    """The caller, from its token: tenant, the team it acts in, who it is, and the teams it administers."""

    tenant_id: str
    team: str
    actor: str
    admin_teams: frozenset[str] = field(default_factory=frozenset[str])
    # files.delete in the team, as `can()` decides it: every member role holds it, a chat-only member does not.
    deletes: bool = True
    # Whether the caller may record what was read from a file: files:edit for a service, files.create for a
    # person until the extract workflow's step writes it.
    edits: bool = True
    # The signed-in person; None for a service. A knowledge base's file asks them `can()` for knowledge.view, the
    # check knowledge search makes, so a citation opens nothing search refuses.
    person: Principal | None = None
    # The id of the person whose own private pictures this one call also opens: documents-service drawing their
    # document.
    pictures_of: str | None = None


def _read_request(row: ReadRequestRow) -> ReadRequest:
    return ReadRequest(
        key=row.request_key,
        file_id=row.file_id,
        document_type_id=row.document_type_id,
        version=row.version,
        status=row.status,
        run_id=row.run_id,
        requested_by=row.requested_by,
        requested_at=row.requested_at,
    )


# The purpose of a file a watched folder brought in.
SOURCE_PURPOSE = "source_file"
# How long a written item keeps the record of one save; its parts and versions follow the file.
SAVES_KEPT = timedelta(days=7)
# A knowledge base's file: stored for a source (an upload, a fetched copy, a drawn PDF) or used by one.


def _knowledge_purpose(purpose: str) -> bool:
    """Every knowledge purpose is named `knowledge_*`, so a new one is guarded without a list to keep."""
    return purpose.startswith("knowledge_")


def _knowledge_file(row: FileRow) -> bool:
    return _knowledge_purpose(row.file.purpose) or any(r.ref_type == "source" for r in row.references)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _new_id() -> str:
    return f"fil_{uuid.uuid4().hex}"


async def _counted(chunks: AsyncIterable[bytes], limit: int, seen: list[int]) -> AsyncIterator[bytes]:
    """Passes `chunks` through, counting bytes, and stops the stream once it is longer than `limit`."""
    async for chunk in chunks:
        seen[0] += len(chunk)
        if seen[0] > limit:
            raise SizeMismatchError(f"the body is longer than the declared {limit} bytes")
        yield chunk


class TenantFiles:
    def __init__(
        self,
        store: StreamingObjectStore,
        files: FilesStore,
        config: FilesConfig,
        *,
        scanning: ScanningMode = "off",
        scanner: Scanner | None = None,
        proxy: bool | None = None,
        clock: Callable[[], datetime] = _utcnow,
        new_id: Callable[[], str] = _new_id,
        settings: StorageSettings | None = None,
    ) -> None:
        """`proxy`: browsers send and fetch bytes through this service instead of signed storage URLs. Always on for
        the local backend, which has no HTTP endpoint of its own; on elsewhere when a bank's network blocks browsers
        from storage. `settings`: the tenant's saved storage settings, which choose each purpose's target,
        limits and retention; without them every file goes to `store` under `config`."""
        if scanning == "inline" and scanner is None:
            raise ValueError("scanning 'inline' needs a scanner")
        if scanning == "off" and config.environment == "prod":
            raise ValueError("scanning 'off' is for development only")
        if config.max_download_url_seconds > store.max_url_seconds:
            raise ValueError("max_download_url_seconds exceeds what the store signs")
        config.retention_class(config.default_retention_class)
        self._store = store
        self._files = files
        self._config = config
        self._scanning: ScanningMode = scanning
        self._scanner = scanner
        self.proxy = store.backend == "local" if proxy is None else proxy or store.backend == "local"
        self._clock = clock
        self._new_id = new_id
        self._settings = settings

    @property
    def engine(self) -> AsyncEngine:
        return self._files.engine

    @property
    def settings(self) -> StorageSettings | None:
        return self._settings

    # ── helpers ──

    async def _config_for(self, tenant: str) -> FilesConfig:
        return await self._settings.config_for(tenant) if self._settings else self._config

    async def _upload_placement(self, tenant: str, purpose: str) -> tuple[StreamingObjectStore, bool]:
        if self._settings is None:
            return self._store, self.proxy
        placed = await self._settings.for_upload(tenant, purpose)
        return placed.store, placed.proxy

    async def _placement(self, row: FileRow) -> tuple[StreamingObjectStore, bool]:
        """The store a file was written to, from its recorded backend and container: a change of target never moves
        files, so reads, deletes and holds go where the bytes are."""
        # A written item is rows: it has no object, so the default store is asked nothing.
        if (
            self._settings is None
            or row.file.storage_backend == ROWS
            or (row.file.storage_backend, row.file.storage_container)
            == (
                self._store.backend,
                self._store.container,
            )
        ):
            return self._store, self.proxy
        placed = await self._settings.located(row.file.tenant_id, row.file.storage_backend, row.file.storage_container)
        return placed.store, placed.proxy

    async def _owned(self, who: Who, file_id: str, *, written: bool = False) -> FileRow:
        """The team's file. A written item is missing to a person on every general route, its maker's included:
        `written` is for the document routes, which then ask who made it, and for a hold."""
        row = await self._files.get(file_id)
        if row is None or row.file.team != who.team:
            raise FileMissingError(file_id)
        if who.person is not None and _knowledge_file(row):
            can(who.person, "knowledge", "view", team=who.team, what="knowledge")
        if row.file.purpose in (WRITTEN_PURPOSE, EXPORT_PURPOSE) and not written:
            raise FileMissingError(file_id)
        if row.file.purpose == PICTURE_PURPOSE and not written:
            viewer = _viewer(who) or who.pictures_of
            if viewer is None or row.file.maker_id != viewer:
                raise FileMissingError(file_id)
        return row

    # What written.py shares with the other use cases.
    owned = _owned
    placement = _placement
    upload_placement = _upload_placement
    config_for = _config_for

    async def owned_row(self, file_id: str) -> FileRow:
        """The rows read again, for a caller `owned` already answered."""
        row = await self._files.get(file_id)
        if row is None:
            raise FileMissingError(file_id)
        return row

    def now(self) -> datetime:
        return self._clock()

    def new_id(self) -> str:
        return self._new_id()

    async def retention_chosen(self, tenant: str, purpose: str) -> str | None:
        """The retention class an admin chose for the purpose, if any."""
        return await self._settings.retention_for(tenant, purpose) if self._settings else None

    def delete_after(self, retention: RetentionClass) -> date | None:
        """A class counted from release starts counting when the last reference goes (remove_reference)."""
        if retention.days is None or retention.after_release:
            return None
        return self._clock().date() + timedelta(days=retention.days)

    async def request_read(self, who: Who, file_id: str, body: ReadRequestIn, *, key: str | None) -> ReadRequest:
        """Asks for a clean file of the caller's team to be read with a document type: the request and its
        file.read_requested event commit together, and the system extract workflow runs as the caller once the relay
        delivers it. A repeat with the same key returns the first request."""
        if not who.edits:
            raise EditNotAllowedError("your role in this team does not change files")
        row = await self._owned(who, file_id)
        self._readable(row)
        values: NewReadRequest = {
            "tenant_id": who.tenant_id,
            "request_key": f"{file_id}:{key or uuid.uuid4().hex}",
            "file_id": file_id,
            "team": row.file.team,
            "requested_by": who.actor,
            "document_type_id": body.document_type_id,
            "version": body.version,
            "type_name": body.type_name,
            "requested_at": self._clock(),
        }
        payload: ReadRequestedPayload = {
            "fileId": file_id,
            "fileName": row.file.name,
            "documentTypeId": body.document_type_id,
            "version": body.version,
            "typeName": body.type_name,
            # The system extract workflow passes these to its Extract step; null reads as today.
            "read": body.read,
            "hint": body.hint,
            "maxPages": body.max_pages,
        }
        return _read_request(await ReadRequestsStore(self._files.engine).request(values, payload))

    async def read_request(self, who: Who, file_id: str, key: str) -> ReadRequest:
        await self._owned(who, file_id)
        found = await ReadRequestsStore(self._files.engine).get(key)
        if found is None or found.file_id != file_id:
            raise FileMissingError(key)
        return _read_request(found)

    async def set_data(self, who: Who, file_id: str, data: FileDataIn) -> FileDetail:
        """Records what was read from an available file of the caller's team, replacing what was recorded before. For
        the same extraction the fields to check never rise again: the read's own save (extraction.read) can
        arrive after a workflow saved it checked or a correction lowered the count, and must not put fields back."""
        if not who.edits:
            raise EditNotAllowedError("your role in this team does not change files")
        row = await self._owned(who, file_id)
        if row.file.status != "available":
            raise UploadStateError(f"{file_id} is {row.file.status}")
        before = FileData.model_validate(row.file.data) if row.file.data else None
        if before and before.extraction_id == data.extraction_id:
            kept = before.fields_to_check
            if kept < data.fields_to_check:
                data = data.model_copy(update={"fields_to_check": kept})
        stored = data.model_dump(mode="json", by_alias=True)
        await self._files.update(file_id, {"data": stored, "read_as": data.type_id, "read_path": data.path})
        found = await self._files.get(file_id)
        assert found is not None
        return self._detail(found, who)

    async def made(self, item_id: str, export_id: str | None = None, *, maker: str | None = None) -> list[MadeRow]:
        return await self._files.made(item_id, export_id, maker=maker)

    async def made_page(self, item_id: str, params: ListParams, *, maker: str) -> ListPage:
        return await self._files.made_page(item_id, params, maker=maker)

    async def add_made(self, item_id: str, team: str, made: MadeRow, *, maker: str) -> bool:
        return await self._files.add_made(item_id, team, made, maker=maker, at=self._clock())

    def detail(self, row: FileRow, who: Who | None) -> FileDetail:
        return self._detail(row, who)

    def _detail(self, row: FileRow, who: Who | None) -> FileDetail:
        """The file as `who` may see it. The storage location (container and key) goes to admins of the file's team
        only (files 8.1); services and other members get none."""
        f = row.file
        sees_storage = who is not None and f.team in who.admin_teams
        retention = self._config.retention_class(f.retention_class_id)
        references = [
            FileReference(
                type=cast(FileReferenceType, r.ref_type),
                id=r.ref_id,
                name=r.name,
                href=r.href,
                added_at=r.added_at,
                blocked=r.blocked,
            )
            for r in row.references
        ]
        return FileDetail(
            id=f.id,
            name=f.name,
            mime=f.mime,
            size=f.size,
            digest=f.digest or "",
            purpose=cast(FilePurpose, f.purpose),
            team=f.team,
            uploaded_by=f.uploaded_by,
            uploaded_at=f.uploaded_at,
            scan=FileScan(
                status=cast(ScanStatus, f.scan_status), engine=f.scan_engine, at=f.scan_at, detail=f.scan_detail
            ),
            sensitivity=cast(FileSensitivity, f.sensitivity),
            sensitivity_suggested=f.sensitivity_suggested,
            retention=FileRetention(class_id=retention.id, class_name=retention.name, delete_after=f.delete_after),
            legal_hold=LegalHold(by=row.hold.placed_by, at=row.hold.placed_at, reason=row.hold.reason)
            if row.hold
            else None,
            immutable=f.immutable,
            reference_count=len(references),
            version_count=f.version_count,
            data=FileData.model_validate(f.data) if f.data else None,
            storage=StorageLocation(
                backend=cast(StorageBackendName, f.storage_backend),
                environment=self._config.environment,
                container=f.storage_container,
                key=f.storage_key,
                region=self._config.region,
                encryption=self._config.encryption,
                locked=f.immutable,
            )
            if sees_storage
            else None,
            versions=[
                FileVersion(
                    version=v.version,
                    digest=v.digest,
                    size=v.size,
                    uploaded_by=v.uploaded_by,
                    uploaded_at=v.uploaded_at,
                    current=v.current,
                )
                for v in row.versions
            ],
            source=_source(row),
            references=references,
        )

    def _row_detail(self, f: ListedFile, who: Who) -> FileListRow:
        """A list row: the record without versions and references, in the console's JSON."""
        hold = (
            HoldRow(id="", placed_by=f.hold_by, placed_at=f.hold_at, reason=f.hold_reason or "")
            if f.hold_by and f.hold_at
            else None
        )
        detail = self._detail(FileRow(file=f, versions=[], references=[], hold=hold), who)
        out = detail.model_dump(
            mode="json",
            by_alias=True,
            exclude={"versions", "references", "source", "delete_blocked_by", "can_edit", "can_delete", "can_publish"},
        )
        return FileListRow.model_validate({**out, "referenceCount": f.reference_count})

    # ── upload ──

    async def _ticket(
        self, store: StreamingObjectStore, proxy: bool, *, file_id: str, key: str, mime: str, size: int
    ) -> UploadTicket:
        if proxy:
            expires_at = self._clock() + timedelta(seconds=self._config.upload_url_seconds)
            url, headers = f"/v1/files/uploads/{file_id}/content", {"Content-Type": mime}
        else:
            signed = await asyncio.to_thread(
                store.presign_put,
                key,
                content_type=mime,
                max_bytes=size,
                expires_in=self._config.upload_url_seconds,
            )
            url, headers, expires_at = signed.url, dict(signed.headers), signed.expires_at
        return UploadTicket(file_id=file_id, upload_url=url, method="PUT", headers=headers, expires_at=expires_at)

    async def _replay(self, who: Who, claimed: tuple[str, str], request_hash: str) -> UploadTicket:
        """The ticket an Idempotency-Key already holds: the same file, a fresh URL. The key with another request is
        refused, so a retry can never swap what was asked for."""
        file_id, held_hash = claimed
        if held_hash != request_hash:
            raise IdempotencyConflictError("this Idempotency-Key was used for a different upload")
        async with isolation.request_transaction():
            row = await self._files.get(file_id)
            if row is None or row.file.team != who.team:
                raise IdempotencyConflictError("the file this Idempotency-Key created has been deleted")
            store, proxy = await self._placement(row)
        # Signed with nothing open: on Azure an expired delegation key makes a signature a network call.
        return await self._ticket(
            store, proxy, file_id=file_id, key=row.file.storage_key, mime=row.file.mime, size=row.file.declared_size
        )

    def claim_for(self, who: Who, key: str, request: BaseModel) -> UploadClaim:
        """An Idempotency-Key as the caller's claim on one request. Outside text is indexed only through its hash
        (database portability D7)."""
        if not 0 < len(key) <= 255:
            raise InvalidUploadError("Idempotency-Key is 1 to 255 characters")
        scope = "\n".join([who.tenant_id, who.team, who.actor, key])
        return {
            "key_hash": hashlib.sha256(scope.encode()).hexdigest(),
            "request_hash": hashlib.sha256(request.model_dump_json().encode()).hexdigest(),
        }

    async def held_claim(self, claim: UploadClaim) -> tuple[str, str] | None:
        return await self._files.idempotent_upload(claim["key_hash"])

    async def create_upload(
        self, who: Who, request: UploadRequest, *, idempotency_key: str | None = None, made: bool = False
    ) -> UploadTicket:
        """A ticket for one upload. With `idempotency_key`, a retry by the same caller in the same team gets the same
        file id back instead of a second upload (files F1)."""
        if not _TEAM.fullmatch(who.team):
            raise InvalidUploadError(f"invalid team {who.team!r}")
        if request.team is not None and request.team != who.team:
            raise InvalidUploadError("the owning team comes from the caller's context")
        if request.purpose == WRITTEN_PURPOSE:
            # Uploaded bytes would skip the escaping and have no revision rows.
            raise InvalidUploadError("A written document is made through /v1/files/written.")
        if request.purpose == EXPORT_PURPOSE and not made:
            raise InvalidUploadError("A file of a written document is made by its download.")
        if request.purpose == PICTURE_PURPOSE and _viewer(who) is None:
            raise InvalidUploadError("A picture for a document is uploaded by a signed-in person.")
        # The gate reads in one transaction, closed before the URL is signed; the row is written after it.
        held: tuple[str, str] | None = None
        async with isolation.request_transaction():
            name = display_name(request.name)
            config = await self._config_for(who.tenant_id)
            check_limits(config, request)
            chosen = await self._settings.retention_for(who.tenant_id, request.purpose) if self._settings else None
            retention = config.retention_class(request.retention_class or chosen or default_class(config, request))
            claim: UploadClaim | None = None
            request_hash = ""
            if idempotency_key is not None:
                claim = self.claim_for(who, idempotency_key, request)
                request_hash = claim["request_hash"]
                held = await self.held_claim(claim)
                if held is not None and await self._files.get(held[0]) is None:
                    # The SDKs build the key from the file itself, so the same file sent after its delete has this key.
                    await self._files.release_upload_key(claim["key_hash"], held[0])
                    held = None
            now = self._clock()
            file_id = self._new_id()
            key = f"{who.tenant_id}/{who.team}/{request.purpose}/{now:%Y}/{now:%m}/{file_id}"
            store, proxy = await self._upload_placement(who.tenant_id, request.purpose)
        if held is not None:
            return await self._replay(who, held, request_hash)
        ticket = await self._ticket(store, proxy, file_id=file_id, key=key, mime=request.mime, size=request.size)
        values: NewUpload = {
            "id": file_id,
            "tenant_id": who.tenant_id,
            "team": who.team,
            "name": name,
            "mime": request.mime,
            "size": request.size,
            "purpose": request.purpose,
            "status": "uploading",
            "scan_status": "pending",
            "sensitivity": request.sensitivity
            if "sensitivity" in request.model_fields_set
            else _SENSITIVITY.get(request.purpose, "internal"),
            "sensitivity_suggested": "sensitivity" not in request.model_fields_set,
            "retention_class_id": retention.id,
            # A class counted from release starts counting when the last reference goes (remove_reference).
            "delete_after": self.delete_after(retention),
            "immutable": False,
            "storage_backend": store.backend,
            "storage_container": store.container,
            "storage_key": key,
            "declared_size": request.size,
            "declared_digest": request.digest,
            "upload_expires_at": ticket.expires_at,
            "uploaded_by": who.actor,
            "maker_id": _viewer(who) if request.purpose == PICTURE_PURPOSE else None,
            "uploaded_at": now,
            "version_count": 0,
        }
        winner = await self._files.insert_upload(values, idempotency=claim)
        if winner is not None:
            # A concurrent request with the same key inserted first; nothing of this one was written.
            return await self._replay(who, winner, request_hash)
        return ticket

    async def put_content(self, who: Who, file_id: str, chunks: AsyncIterable[bytes], *, content_type: str) -> None:
        """The proxy upload: the bytes of an open upload, streamed into storage with the ticket's checks."""
        row = await self._owned(who, file_id)
        store, proxy = await self._placement(row)
        if not proxy:
            raise UploadStateError("uploads go to the signed storage URL; this service does not take the bytes")
        if row.file.status != "uploading":
            raise UploadStateError(f"{file_id} is {row.file.status}")
        if row.file.upload_expires_at is not None and self._clock() >= row.file.upload_expires_at:
            raise UploadStateError(f"the upload ticket for {file_id} has expired")
        if content_type != row.file.mime:
            raise UploadVerificationError(f"sent {content_type}; the ticket is for {row.file.mime}")
        seen = [0]
        try:
            await store.put_stream(
                row.file.storage_key, _counted(chunks, row.file.declared_size, seen), content_type=row.file.mime
            )
        except ObjectExistsError as error:
            raise UploadStateError(f"{file_id} already has its bytes") from error

    async def complete(self, who: Who, file_id: str, *, written: bool = False) -> CompletedUpload:
        row = await self._owned(who, file_id, written=written)
        if row.file.status == "available":
            return CompletedUpload(file=self._detail(row, who), deduplicated=False)
        if row.file.status != "uploading":
            raise UploadStateError(f"{file_id} is {row.file.status}")
        key = row.file.storage_key
        store, _ = await self._placement(row)
        info = await asyncio.to_thread(store.head, key)
        if info is None:
            raise UploadMissingError(file_id)
        declared = row.file.declared_size
        if info.size != declared:
            raise await self._reject(row, SizeMismatchError(f"stored {info.size} bytes; declared {declared}"))
        try:
            head = await store.read_range(key, start=0, length=min(SNIFF_BYTES, declared))
            proven = prove(row.file.mime, row.file.name, head)
            check_type(await self._config_for(who.tenant_id), row.file.purpose, proven.mime, proven.extensions)
        except (UploadVerificationError, TypeNotAllowedError) as error:
            raise await self._reject(row, error) from None

        # The digest is computed from the stored bytes; a declared digest is only compared with it, so dedupe never
        # hands a caller another team's object, or another object, on the strength of a claim.
        hasher, size = hashlib.sha256(), 0
        async for chunk in store.open_read(key):
            hasher.update(chunk)
            size += len(chunk)
        digest = hasher.hexdigest()
        if size != declared:
            raise await self._reject(row, SizeMismatchError(f"read {size} bytes; declared {declared}"))
        if row.file.declared_digest is not None and row.file.declared_digest != digest:
            raise await self._reject(
                row, DigestMismatchError(f"stored sha256 {digest}; declared {row.file.declared_digest}")
            )

        now = self._clock()
        values: UploadCompleted = {
            "digest": digest,
            "mime": proven.mime,
            "sniffed_mime": proven.mime if proven.signed else None,
            "status": "available",
            "upload_expires_at": None,
            "version_count": 1,
        }
        if self._scanning == "off":
            values["scan_status"] = "clean"
            values["scan_engine"] = "off"
            values["scan_at"] = now
            values["scan_detail"] = "scanning is off"
        elif self._scanning == "inline":
            assert self._scanner is not None
            result = await asyncio.to_thread(self._scanner.scan, store.iter_bytes(key))
            values["scan_status"] = result.status
            values["scan_engine"] = result.engine
            values["scan_at"] = now
            values["scan_detail"] = result.detail
        version: NewVersion = {
            "version": 1,
            "digest": digest,
            "size": size,
            "storage_key": key,
            "uploaded_by": row.file.uploaded_by,
            "uploaded_at": now,
            "current": True,
        }
        # A private picture and a made file claim no digest, so neither is ever one file with another, whichever
        # came first.
        claim = row.file.purpose not in (PICTURE_PURPOSE, EXPORT_PURPOSE)
        existing = await self._files.make_available(file_id, values, version, claim=claim)
        if existing is not None and existing != file_id:
            held = await self._files.get(existing)
            assert held is not None
            if _knowledge_file(held) != _knowledge_purpose(row.file.purpose):
                # Never one file for a knowledge base and an attachment: the base's file would answer an upload by a
                # person who may not read knowledge, and an attachment a base reused would close to its sender.
                existing = await self._files.make_available(file_id, values, version, claim=False)
        if existing == file_id:
            # Another complete of this same ticket won the race and made it available; this one is a repeat, and
            # deleting the object or the row here would delete the file it just completed.
            done = await self._files.get(file_id)
            assert done is not None
            return CompletedUpload(file=self._detail(done, who), deduplicated=False)
        if existing is not None:
            await asyncio.to_thread(store.delete, key)
            await self._files.repoint_idempotency(file_id, existing)
            await self._files.remove(file_id)
            first = await self._files.get(existing)
            assert first is not None
            if first.file.purpose == SAMPLE_PURPOSE and row.file.purpose != SAMPLE_PURPOSE:
                # Files shows what people use a file for: a document type sample's bytes arriving as a mail or
                # chat attachment take that purpose. Nothing else changes on dedupe, so an attachment later uploaded
                # as a sample stays the attachment.
                await self._files.update(existing, {"purpose": row.file.purpose})
                first = await self._files.get(existing)
                assert first is not None
            if LEVELS.index(row.file.sensitivity) > LEVELS.index(first.file.sensitivity):
                # The same bytes are never less protected than their strictest upload says.
                await self._files.update(
                    existing, {"sensitivity": row.file.sensitivity, "sensitivity_suggested": False}
                )
                first = await self._files.get(existing)
                assert first is not None
            return CompletedUpload(file=self._detail(first, who), deduplicated=True)

        retention = self._config.retention_class(row.file.retention_class_id)
        if retention.worm and row.file.delete_after is not None:
            await asyncio.to_thread(store.set_retention, key, retain_until(row.file.delete_after), "compliance")
            await self._files.update(file_id, {"immutable": True})
        done = await self._files.get(file_id)
        assert done is not None
        return CompletedUpload(file=self._detail(done, who), deduplicated=False)

    async def _reject[E: FilesError](self, row: FileRow, error: E) -> E:
        store, _ = await self._placement(row)
        await asyncio.to_thread(store.delete, row.file.storage_key)
        await self._files.update(row.file.id, {"status": "rejected"})
        return error

    # ── read ──

    async def get(self, who: Who, file_id: str) -> FileDetail:
        row = await self._owned(who, file_id)
        return self._detail(row, who).model_copy(update={"delete_blocked_by": self.delete_blocked_by(row)})

    async def limits(self, who: Who) -> UploadLimits:
        """What the upload component enforces before asking for a ticket: the tenant's purpose limits, the ones
        `create_upload` checks, and whether files are scanned."""
        config = await self._config_for(who.tenant_id)
        return UploadLimits(per_purpose=list(config.limits), scanning=self._scanning != "off")

    async def options(
        self, who: Who, *, search: str, cursor: str | None, limit: int, ids: list[str] | None
    ) -> OptionsPage:
        """The file picker: the team's files labelled by name with size and date as the hint. A file not scanned clean
        is shown but cannot be picked, since nothing may use it yet (files 5.3.4)."""
        offset, window = options_window(None if ids else cursor, limit)
        rows = await self._files.options(
            who.team, search=search, offset=offset, limit=window, ids=ids, viewer=_viewer(who)
        )
        options = [
            {
                "id": r.id,
                "label": r.name,
                "hint": f"{_size(r.size)} · {r.uploaded_at:%d %b %Y}",
                "disabled": None if r.scan_status == "clean" else f"Not usable: scan is {r.scan_status}",
            }
            for r in rows
        ]
        return OptionsPage.model_validate(options_page(options, offset, limit))

    async def list(
        self,
        who: Who,
        params: ListParams,
        *,
        mine: bool = False,
        ref_type: FileReferenceType | None = None,
        ref_id: str | None = None,
        uploaded_after: datetime | None = None,
        uploaded_before: datetime | None = None,
        view: str = "all",
    ) -> FileList:
        page, counts = await self._files.list(
            who.team,
            params,
            viewer=_viewer(who),
            purposes=get_args(FilePurpose),
            uploaded_by=who.actor if mine else None,
            ref_type=ref_type,
            ref_id=ref_id,
            uploaded_after=uploaded_after,
            uploaded_before=uploaded_before,
            view=view,
            now=self._clock(),
        )
        rows = [self._row_detail(ListedFile.model_validate(r), who) for r in page["data"]]
        return FileList(
            data=rows,
            pagination=Pagination.model_validate(page["pagination"]),
            facets=page["facets"],
            view_counts=counts,
        )

    @staticmethod
    def _readable(row: FileRow) -> None:
        if row.file.status != "available":
            raise UploadStateError(f"{row.file.id} is {row.file.status}")
        if row.file.scan_status == "infected":
            raise QuarantinedError(f"{row.file.id} is quarantined: {row.file.scan_detail}")
        if row.file.scan_status != "clean":
            raise NotScannedError(f"{row.file.id} scan is {row.file.scan_status}")

    async def download_url(self, who: Who, file_id: str, *, expires_in: int | None = None) -> DownloadLink:
        # The gate reads in one transaction, closed before the link is signed.
        async with isolation.request_transaction():
            row = await self._owned(who, file_id)
            self._readable(row)
            config = await self._config_for(who.tenant_id)
            ttl = expires_in if expires_in is not None else config.max_download_url_seconds
            if not 0 < ttl <= config.max_download_url_seconds:
                raise DownloadTtlError(f"download links last at most {config.max_download_url_seconds} seconds")
            store, proxy = await self._placement(row)
        if proxy:
            url = f"/v1/files/{file_id}/content"
        else:
            url = await asyncio.to_thread(
                store.presign_get, row.file.storage_key, expires_in=ttl, filename=row.file.name
            )
        return DownloadLink(url=url, expires_at=self._clock() + timedelta(seconds=ttl), ttl_seconds=ttl)

    async def open_content(
        self, who: Who, file_id: str, *, version: int | None = None
    ) -> tuple[FileDetail, AsyncIterator[bytes]]:
        """A clean file's detail and its bytes as a stream, for the proxy download and service reads. `version` reads
        an earlier version, which downloads once its own scan is clean whatever the newest version's state."""
        row = await self._owned(who, file_id)
        key = row.file.storage_key
        if version is None:
            self._readable(row)
        else:
            held = next((v for v in row.versions if v.version == version), None)
            if held is None:
                raise FileMissingError(f"{file_id} version {version}")
            if row.file.status != "available":
                raise UploadStateError(f"{file_id} is {row.file.status}")
            if held.scan_status != "clean":
                raise NotScannedError(f"{file_id} version {version} scan is {held.scan_status}")
            key = held.storage_key
        store, _ = await self._placement(row)
        return self._detail(row, who), store.open_read(key)

    # ── delete ──

    def delete_blocked_by(self, row: FileRow) -> str | None:
        """Why the file cannot be deleted now, in words a person reads; None when it can. Delete refuses on the same
        rules, so the sheet and the 409 never disagree."""
        if row.references:
            n = len(row.references)
            return f"Used by {n} record{'s' if n != 1 else ''}. Remove it from each first."
        if row.hold is not None:
            return f"Under legal hold: {row.hold.reason}"
        retention = self._config.retention_class(row.file.retention_class_id)
        delete_after = row.file.delete_after
        if (
            (retention.keep_until_end or retention.worm or row.file.immutable)
            and delete_after is not None
            and self._clock().date() <= delete_after
        ):
            return f"Retained until {delete_after.isoformat()}."
        return None

    async def delete(self, who: Who, file_id: str, *, written: bool = False) -> None:
        if not who.deletes:
            raise DeleteNotAllowedError("Your role in this team does not delete files.")
        row = await self._owned(who, file_id, written=written)
        if row.references:
            raise FileReferencedError(f"{file_id} is used by {len(row.references)} record(s)")
        if row.hold is not None:
            raise FileHeldError(f"{file_id} is under legal hold")
        if (blocked := self.delete_blocked_by(row)) is not None:
            raise FileRetainedError(f"{file_id}: {blocked}")
        if row.file.purpose == WRITTEN_PURPOSE:
            # A document's downloads go with it.
            for made in await self._files.made(file_id, maker=row.file.maker_id):
                with contextlib.suppress(FileMissingError):
                    await self.delete(who, made.file_id, written=True)
        store, _ = await self._placement(row)
        gone = _object_keys(row)
        await _drop(store, gone)
        payload: FileDeletedPayload = {
            "fileId": file_id,
            "digest": row.file.digest,
            # A written item's title and a private picture's name are their maker's alone.
            "name": {WRITTEN_PURPOSE: "A document", EXPORT_PURPOSE: "A document", PICTURE_PURPOSE: "A picture"}.get(
                row.file.purpose, row.file.name
            ),
            "deletedBy": who.actor,
        }
        named = await self._files.remove(file_id, event={"team": row.file.team, "payload": payload}) or []
        # A version committed after `row` was read.
        await _drop(store, [key for key in named if key not in gone])

    async def purge_released(self, today: date | None = None) -> int:
        """Deletes every file of a class counted from release (knowledge snapshots), and every download of a written
        document, whose days have passed, each as its own tenant and team through `delete`, so a file used again,
        held or retained stays. Deleted written items past their days go too. The number deleted."""
        purposes = [p for c in self._config.retention_classes if c.after_release for p in c.purposes]
        purposes.append(EXPORT_PURPOSE)
        deleted = 0
        for tenant, team, file_id in await self._files.released_due(purposes, today or self._clock().date()):
            with isolation.scope(tenant, team):
                try:
                    await self.delete(Who(tenant, team, "retention"), file_id, written=True)
                except (FileReferencedError, FileHeldError, FileRetainedError, FileMissingError):
                    continue
                deleted += 1
        return deleted + await self._remove_deleted(today or self._clock().date())

    async def _remove_deleted(self, today: date) -> int:
        """Removes each deleted written item past its days and under no hold, with its downloads. The number
        removed."""
        removed = 0
        for tenant, team in await self._files.written_teams():
            with isolation.scope(tenant, team):
                for file_id, maker in await self._files.deleted_due(today):
                    if (row := await self._files.get(file_id)) is None:
                        continue
                    made = await self._files.made(file_id, maker=maker)
                    payload: FileDeletedPayload = {
                        "fileId": file_id,
                        "digest": row.file.digest,
                        "name": "A document",
                        "deletedBy": "retention",
                    }
                    if await self._files.remove(file_id, event={"team": team, "payload": payload}, due=today) is None:
                        continue
                    removed += 1
                    for download in made:
                        with contextlib.suppress(FileMissingError, FileHeldError, FileRetainedError):
                            await self.delete(Who(tenant, team, "retention"), download.file_id, written=True)
        return removed

    async def forget_saves(self, now: datetime | None = None) -> int:
        """Removes the records of written items' saves older than SAVES_KEPT, each team's as that team. Parts and
        versions stay. The number removed."""
        cutoff = (now or self._clock()) - SAVES_KEPT
        removed = 0
        for tenant, team in await self._files.edited_before(cutoff):
            with isolation.scope(tenant, team):
                # In batches: SQL Server locks the whole table once one statement removes thousands of rows.
                while batch := await self._files.forget_saves(cutoff):
                    removed += batch
        return removed

    async def bulk_delete(self, who: Who, ids: list[str]) -> BulkResult:
        """Deletes each file the rules allow; one that cannot be deleted is skipped with the reason the sheet shows."""
        done: list[str] = []
        skipped: list[Skipped] = []
        for file_id in ids:
            try:
                row = await self._owned(who, file_id)
            except FileMissingError:
                skipped.append(Skipped(id=file_id, reason="not found"))
                continue
            if (blocked := self.delete_blocked_by(row)) is not None:
                skipped.append(Skipped(id=file_id, reason=blocked))
                continue
            await self.delete(who, file_id)
            done.append(file_id)
        return BulkResult(updated=done, skipped=skipped)

    # ── legal hold ──

    async def set_legal_hold(self, who: Who, ids: list[str], *, hold: bool, reason: str) -> BulkResult:
        """Places or releases holds on files of the caller's team; a file not found is skipped with its reason. The
        storage-level hold is set too, so a hold holds against a storage administrator (files 5.6.5)."""
        if who.team not in who.admin_teams:
            raise HoldRefusedError("only an admin of the file's team places or releases a legal hold")
        if not reason.strip():
            raise ReasonRequiredError("a legal hold needs a reason")
        done: list[str] = []
        skipped: list[Skipped] = []
        for file_id in ids:
            try:
                # A hold reaches a written item too: the team's admin keeps a record and reads nothing.
                row = await self._owned(who, file_id, written=True)
            except FileMissingError:
                skipped.append(Skipped(id=file_id, reason="not found"))
                continue
            if row.file.status != "available":
                skipped.append(Skipped(id=file_id, reason=f"file is {row.file.status}"))
                continue
            if hold == (row.hold is not None):
                skipped.append(Skipped(id=file_id, reason="already held" if hold else "not held"))
                continue
            store, _ = await self._placement(row)
            for key in _object_keys(row):
                await asyncio.to_thread(store.set_legal_hold, key, hold)
            now = self._clock()
            if hold:
                hold_id = f"hold_{uuid.uuid4().hex}"
                await self._files.place_hold(file_id, hold_id, by=who.actor, at=now, reason=reason)
            else:
                assert row.hold is not None
                await self._files.release_hold(row.hold.id, by=who.actor, at=now, reason=reason)
            done.append(file_id)
            if row.file.purpose == WRITTEN_PURPOSE and (
                made := await self._files.made(file_id, maker=row.file.maker_id)
            ):
                # A hold on a document holds its downloads; their ids are not answered.
                await self.set_legal_hold(who, [m.file_id for m in made], hold=hold, reason=reason)
        return BulkResult(updated=done, skipped=skipped)

    async def carry_hold(self, who: Who, document_id: str, file_id: str, held: HoldRow) -> None:
        """Puts a document's standing hold on a download just made from it. Nothing is decided here, so it asks no
        admin standing: releasing the document's hold releases this one with it."""
        row = await self._owned(who, file_id, written=True)
        store, _ = await self._placement(row)
        for key in _object_keys(row):
            await asyncio.to_thread(store.set_legal_hold, key, True)
        await self._files.carry_hold(file_id, f"hold_{uuid.uuid4().hex}", held=held, source=document_id)

    # ── watched folders ──

    async def put_source(
        self, tenant: str, team: str, found: SourceFile, content: bytes, *, actor: str, then: Written | None = None
    ) -> tuple[str, int | None]:
        """What a check fetched for one source file, written as that file's next version: found by its source key
        only, never by its bytes. The same bytes as the newest version write nothing and answer (file id, None). A new
        version is scanned on its own and answers 423 until it is clean, while older versions still download. `then`
        runs in the version's transaction (the watch's event); when it raises, nothing is written and the bytes are
        deleted."""
        file_id = self._new_id()
        store, _ = await self._upload_placement(tenant, SOURCE_PURPOSE)
        digest = hashlib.sha256(content).hexdigest()
        key = f"{tenant}/{team}/{SOURCE_PURPOSE}/{file_id}-{digest[:12]}"
        proven = prove(found["mime"], found["name"], content[:SNIFF_BYTES])
        now = self._clock()

        async def once() -> AsyncIterator[bytes]:
            yield content

        with contextlib.suppress(ObjectExistsError):
            await store.put_stream(key, once(), content_type=proven.mime)
        new_file: NewUpload = {
            "id": file_id, "tenant_id": tenant, "team": team, "name": found["name"], "mime": proven.mime,
            "size": len(content), "purpose": SOURCE_PURPOSE, "status": "available", "scan_status": "pending",
            "sensitivity": _SENSITIVITY[SOURCE_PURPOSE], "sensitivity_suggested": True,
            "retention_class_id": self._config.default_retention_class, "immutable": False,
            "storage_backend": store.backend, "storage_container": store.container, "storage_key": key,
            "declared_size": len(content), "uploaded_by": actor, "uploaded_at": now, "version_count": 0,
        }  # fmt: skip
        version: SourceVersion = {"digest": digest, "size": len(content), "storage_key": key,
                                  "source_tag": found.get("marker"), "at": now}  # fmt: skip
        try:
            entry, number = await self._files.put_source_version(
                team, new_file, {**found, "mime": proven.mime}, version, then=then
            )
        except BaseException:
            await asyncio.to_thread(store.delete, key)
            raise
        if number is None:
            # The newest version already holds these bytes: the object just written is nobody's.
            await asyncio.to_thread(store.delete, key)
            return entry, None
        # Read after the version commits, so a hold placed while it was written is seen: under hold, every version's
        # bytes are held, and a set_legal_hold that ran before this version existed did not reach its object.
        if (written := await self._files.get(entry)) is not None and written.hold is not None:
            await asyncio.to_thread(store.set_legal_hold, key, True)
        if self._scanning == "off":
            status, engine, detail = "clean", "off", "scanning is off"
        elif self._scanning == "inline":
            assert self._scanner is not None
            result = await asyncio.to_thread(self._scanner.scan, store.iter_bytes(key))
            status, engine, detail = result.status, result.engine, result.detail
        else:
            status, engine, detail = "pending", None, None
        await self._scanned(entry, number, status, engine, detail, newest=True)
        return entry, number

    async def _scanned(
        self, file_id: str, version: int | None, status: str, engine: str | None, detail: str | None, *, newest: bool
    ) -> None:
        """One version's verdict, the only writer of a scan: it sets that version, and the file's own status only when
        it is the newest version, which is what a download gets."""
        now = self._clock()
        if version is not None:
            await self._files.set_version_scan(file_id, version, status, now)
        if not newest:
            return
        change: FileChange = {"scan_status": status, "scan_at": now}
        if engine is not None:
            change["scan_engine"] = engine
            change["scan_detail"] = detail
        await self._files.update(file_id, change)
        await self._files.set_blocked(file_id, f"Quarantined: {detail}" if status == "infected" else None)

    # ── for other services ──

    async def write(
        self,
        who: Who,
        request: UploadRequest,
        chunks: AsyncIterable[bytes],
        *,
        idempotency_key: str | None = None,
        made: bool = False,
    ) -> CompletedUpload:
        """A file a service produces or receives (mail attachments, evidence, chat uploads it proxies): the same
        ticket, size, type and digest checks as a browser upload, without a signed URL (files F19). A retry with the
        same `idempotency_key` returns the file the first call stored."""
        ticket = await self.create_upload(who, request, idempotency_key=idempotency_key, made=made)
        row = await self._owned(who, ticket.file_id, written=made)
        if row.file.status == "available":
            return CompletedUpload(file=self._detail(row, who), deduplicated=False)
        seen = [0]
        # A retry whose first attempt stored the bytes and stopped before completing finds them in place.
        store, _ = await self._placement(row)
        with contextlib.suppress(ObjectExistsError):
            await store.put_stream(
                row.file.storage_key, _counted(chunks, request.size, seen), content_type=request.mime
            )
        return await self.complete(who, ticket.file_id, written=made)

    async def add_reference(
        self, who: Who, file_id: str, *, type: FileReferenceType, ref_id: str, name: str, href: str | None, owner: str
    ) -> FileDetail:
        """Checks the file is clean and adds the reference in one call, so nothing reads the file between the check
        and the reference (files 5.3.4: pending, infected or failed answer 409)."""
        if not _REF_ID.fullmatch(ref_id):
            raise InvalidUploadError(f"invalid reference id {ref_id!r}")
        row = await self._owned(who, file_id)
        try:
            self._readable(row)
        except NotDownloadableError as error:
            raise UploadStateError(f"{file_id} cannot be attached: {error}") from error
        reference: NewReference = {
            "file_id": file_id,
            "ref_type": type,
            "ref_id": ref_id,
            "owner_service": owner,
            "name": name[:255],
            "href": href,
            "added_at": self._clock(),
            "blocked": None,
        }
        await self._files.add_reference(reference)
        if (
            self._config.retention_class(row.file.retention_class_id).after_release
            and row.file.delete_after is not None
        ):
            await self._files.update(file_id, {"delete_after": None})
        return await self.get(who, file_id)

    async def remove_reference(self, who: Who, file_id: str, *, type: FileReferenceType, ref_id: str) -> FileDetail:
        await self._owned(who, file_id)
        await self._files.remove_reference(file_id, type, ref_id)
        row = await self._owned(who, file_id)
        retention = self._config.retention_class(row.file.retention_class_id)
        if retention.after_release and retention.days is not None and not row.references:
            # The last record let it go: its retention counts from today.
            await self._files.update(file_id, {"delete_after": self._clock().date() + timedelta(days=retention.days)})
        return await self.get(who, file_id)

    async def record_scan(
        self, tenant: str, file_id: str, result: ScanResult, *, version: int | None = None, digest: str | None = None
    ) -> FileDetail:
        """The scan-result hook for an asynchronous scanner (ClamAV loop, Defender, GuardDuty). The tenant comes from
        the scanner's service token; the result names the version it scanned, by number or digest, and sets only that
        one. A file of one version may leave it out. Named by both, they must be one version's: a verdict on version 1
        sent with version 2's digest would otherwise clear version 2, which was never scanned."""
        row = await self._files.get(file_id)
        if row is None:
            raise FileMissingError(file_id)
        versions = row.versions
        newest = max((v.version for v in versions), default=None)
        if version is not None and digest is not None:
            named = next((v for v in versions if v.version == version), None)
            if named is None:
                raise FileMissingError(f"{file_id} has no version {version}")
            if named.digest != digest:
                raise InvalidUploadError(f"{file_id} version {version} does not hold the bytes with digest {digest}")
        if version is not None or digest is not None:
            # Bytes that came back (version 3 the same as version 1) share a digest: the verdict holds for each.
            numbers: list[int | None] = [
                v.version for v in versions if v.version == version or (digest is not None and v.digest == digest)
            ]
            if not numbers:
                raise FileMissingError(f"{file_id} has no version {version or digest}")
        elif len(versions) > 1:
            raise InvalidUploadError(f"{file_id} has {len(versions)} versions; name the version the verdict is for")
        else:
            numbers = [versions[0].version if versions else None]
        for number in numbers:
            await self._scanned(file_id, number, result.status, result.engine, result.detail, newest=number == newest)
        done = await self._files.get(file_id)
        assert done is not None
        return self._detail(done, None)


def _object_keys(row: FileRow) -> list[str]:
    """Every stored object of the file: its own and each version's (a watched file keeps one per version), so a delete
    or a legal hold reaches every version's bytes."""
    return [k for k in dict.fromkeys([row.file.storage_key, *(v.storage_key for v in row.versions)]) if k]


async def _drop(store: StreamingObjectStore, keys: Sequence[str]) -> None:
    for key in keys:
        if await asyncio.to_thread(store.head, key) is not None:
            await asyncio.to_thread(store.delete, key)


def _source(row: FileRow) -> FileSource | None:
    """Where a watched folder's file came from; None for an upload."""
    f = row.file
    if f.source_scope != "source":
        return None
    current = next((v for v in row.versions if v.current), None)
    return FileSource(
        watch_id=f.watch_id,
        watch_name=row.watch_name,
        path=f.source_path,
        changed_at=current.source_changed_at if current else None,
        removed_at=f.removed_at,
        access_list=f.access_list,
        access_read_at=f.access_read_at,
        was_path=row.was_path,
    )


__all__ = [
    "DeleteRefusedError",
    "HoldRefusedError",
    "IdempotencyConflictError",
    "ReasonRequiredError",
    "ScanningMode",
    "TenantFiles",
    "Who",
]


def _viewer(who: Who) -> str | None:
    """The signed-in person whose own private pictures the call reaches; None for a service or an API key."""
    return who.person.sub if who.person is not None and who.person.kind == "person" else None


def _size(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MB" if n >= 1024 * 1024 else f"{max(1, round(n / 1024))} KB"
