# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The Word and PDF files made from a written item: documents-service keeps them and reads their scan states, and the
person fetches them. Starting one is documents-service's /v1/written."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ops_contracts.pieces import ExportFormat
from ops_files.app import Caller, person_scope, stream_file
from ops_files.models import MAX_NUMBER
from ops_files.tenant_files import TenantFiles
from ops_files.written import WrittenItems
from ops_files.written_made import MadeFiles
from ops_files.written_models import ClosedVersion, ExportScans, KeptExport
from ops_files.written_routes import INTERNAL, DocumentId
from ops_identity.fastapi import CurrentCaller
from ops_service_kit.errors import Forbidden, TooLarge
from ops_service_kit.http import Envelope, ok
from ops_service_kit.listing import ListQuery

# Above any document with its pictures; the tenant's own limit for the purpose may be lower.
MAX_MADE_BYTES = 50 * 1024 * 1024


def _documents_only(p: CurrentCaller) -> None:
    if p.kind != "service" or p.sub != "service:documents":
        raise Forbidden("Only documents-service calls this.", code="scope_required")


# Beside `person_scope`: documents-service acts for the person, who cannot call the route themselves.
DOCUMENTS_ONLY = Depends(_documents_only)


def written_export_router(files: TenantFiles) -> APIRouter:
    made = MadeFiles(files)
    items = WrittenItems(files)
    router = APIRouter(prefix="/v1/files/written", tags=["files"])

    @router.post(
        "/{document_id}/versions/{version}/close",
        name="close_written_version",
        response_model=Envelope[ClosedVersion],
        dependencies=[person_scope(), DOCUMENTS_ONLY],
        openapi_extra=INTERNAL,
    )
    async def close_written_version(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, version: int, who: Caller
    ) -> JSONResponse:
        """No later save joins the version, so what a download was made from stays as it was. Safe to repeat."""
        await items.close(who, document_id, version)
        return ok({"version": version})

    @router.put(
        "/{document_id}/exports/{export_id}",
        name="keep_written_export",
        status_code=201,
        response_model=Envelope[KeptExport],
        responses={200: {"model": Envelope[KeptExport], "description": "The job's file was already kept"}},
        dependencies=[person_scope(), DOCUMENTS_ONLY],
        openapi_extra=INTERNAL,
    )
    async def keep_written_export(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId,
        export_id: DocumentId,
        *,
        who: Caller,
        format: ExportFormat,
        version: Annotated[int, Query(ge=1, le=MAX_NUMBER)],
        request: Request,
    ) -> JSONResponse:
        """Keeps a made file, the raw bytes as the body, as a new file that waits for its scan. 200 with the kept file
        when the job already has one. 413."""
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_MADE_BYTES:
                raise TooLarge("The made file is too large to keep.", code="payload_too_large")
        kept, new = await made.keep(who, document_id, export_id, format=format, version=version, data=bytes(data))
        return ok(kept.model_dump(mode="json", by_alias=True), 201 if new else 200)

    @router.get(
        "/{document_id}/exports",
        name="list_export_scans",
        response_model=Envelope[ExportScans],
        dependencies=[person_scope(), DOCUMENTS_ONLY],
        openapi_extra=INTERNAL,
    )
    async def list_export_scans(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, who: Caller, q: ListQuery
    ) -> JSONResponse:
        """The item's version now and the scan state of each file made from it, a page at a time; `ids` names the
        jobs to answer for."""
        return ok((await made.scans(who, document_id, q)).model_dump(mode="json", by_alias=True))

    @router.get(
        "/{document_id}/exports/{export_id}/content",
        name="read_written_export",
        response_class=StreamingResponse,
        responses={
            200: {
                "description": "The file's bytes",
                "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
            }
        },
    )
    async def read_written_export(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, export_id: DocumentId, who: Caller
    ) -> StreamingResponse:
        """The made file, named from the title. 423 `locked` until its scan is clean."""
        detail, chunks = await made.content(who, document_id, export_id)
        return await stream_file(detail, chunks)

    return router
