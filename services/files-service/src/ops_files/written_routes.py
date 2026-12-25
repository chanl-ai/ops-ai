# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""/v1/files/written: a document written section by section. None of these routes takes a service token, so a call
with no person or API key behind it is refused (`who`)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query
from fastapi.responses import JSONResponse

from ops_files.app import Caller, IdempotencyKey
from ops_files.models import MAX_NUMBER, NO_CONTROL, WrittenDocument, WrittenIn, WrittenSectionWrite
from ops_files.tenant_files import TenantFiles
from ops_files.written import WrittenDocuments
from ops_service_kit.http import Envelope, ok

DocumentId = Annotated[str, Path(pattern=NO_CONTROL)]


def written_router(files: TenantFiles) -> APIRouter:
    documents = WrittenDocuments(files)
    router = APIRouter(prefix="/v1/files/written", tags=["files"])

    @router.post("", name="start_written", status_code=201, response_model=Envelope[WrittenDocument])
    async def start_written(  # pyright: ignore[reportUnusedFunction]
        body: WrittenIn, who: Caller, idempotency_key: IdempotencyKey = None
    ) -> JSONResponse:
        """A new document with its sections empty: version 1, revision 1. A repeat with the same Idempotency-Key and
        body answers that document as it is now; the key with another body is 409."""
        made = await documents.start(who, body, idempotency_key=idempotency_key)
        return ok(made.model_dump(mode="json", by_alias=True), 201)

    @router.get("/{document_id}", name="get_written", response_model=Envelope[WrittenDocument])
    async def get_written(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, who: Caller, revision: Annotated[int | None, Query(ge=1, le=MAX_NUMBER)] = None
    ) -> JSONResponse:
        """The document as stored, the newest revision when none is named."""
        found = await documents.get(who, document_id, revision=revision)
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.put("/{document_id}/sections/{key}", name="write_section", response_model=Envelope[WrittenDocument])
    async def write_section(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, key: str, body: WrittenSectionWrite, who: Caller
    ) -> JSONResponse:
        """Writes one section's text over `baseRevision`. 409 `stale_revision` with the outline now when anyone but
        this turn wrote after it; the same text and sources again store nothing."""
        written = await documents.write_section(who, document_id, key, body)
        return ok(written.model_dump(mode="json", by_alias=True))

    return router
