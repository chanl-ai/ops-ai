# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A written item's past: what one reply changed and its undo, the versions, a comparison and a restore."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from ops_files.app import Caller, person_scope
from ops_files.tenant_files import TenantFiles
from ops_files.written_history import WrittenHistory
from ops_files.written_models import (
    CHANGED,
    Comparison,
    RestoreIn,
    TurnChanges,
    VersionRow,
    WrittenBase,
    WrittenRestored,
    WrittenUndone,
)
from ops_files.written_routes import DocumentId, not_built
from ops_service_kit.http import Envelope, ListResult, ok
from ops_service_kit.listing import ListQuery


def written_history_router(files: TenantFiles) -> APIRouter:
    history = WrittenHistory(files)
    router = APIRouter(prefix="/v1/files/written", tags=["files"])

    @router.get(
        "/{document_id}/turns/{turn_id}/changes",
        name="get_turn_changes",
        response_model=Envelope[TurnChanges],
        dependencies=[person_scope()],
    )
    async def get_turn_changes(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, turn_id: DocumentId, who: Caller
    ) -> JSONResponse:
        """Each part one reply wrote, as it was before and as the reply left it, and whether that can be undone."""
        found = await history.turn_changes(who, document_id, turn_id)
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.post(
        "/{document_id}/turns/{turn_id}/undo",
        name="undo_written_turn",
        response_model=Envelope[WrittenUndone],
        responses={409: CHANGED},
    )
    async def undo_written_turn(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, turn_id: DocumentId, body: WrittenBase, who: Caller
    ) -> JSONResponse:
        """Puts back the parts one reply wrote, as a new version. 409 `changed_since` when one of them no longer reads
        as the reply left it; `error.details.reason` is `edited` or `later_change`. The person's own press: a service
        acting for them is refused."""
        found = await history.undo(who, document_id, turn_id, body)
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.post(
        "/{document_id}/turns/{turn_id}/redo",
        name="redo_written_turn",
        response_model=Envelope[WrittenUndone],
        responses={409: CHANGED},
    )
    async def redo_written_turn(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, turn_id: DocumentId, body: WrittenBase, who: Caller
    ) -> JSONResponse:
        """Takes the newest Undo of one reply back, as a new version. 409 `changed_since` when a part it put back no
        longer reads that way. Writes nothing where the reply was not undone. The person's own press: a service acting
        for them is refused."""
        found = await history.redo(who, document_id, turn_id, body)
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.get(
        "/{document_id}/versions",
        name="list_written_versions",
        response_model=Envelope[ListResult[VersionRow]],
        dependencies=[person_scope()],
    )
    async def list_written_versions(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, who: Caller, q: ListQuery
    ) -> JSONResponse:
        """The versions, newest first: who made each and in a line what it changed."""
        found = await history.versions(who, document_id, q)
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.get(
        "/{document_id}/versions/{version}/changes",
        name="compare_written_version",
        response_model=Envelope[Comparison],
        dependencies=[person_scope()],
    )
    async def compare_written_version(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId,
        version: int,
        who: Caller,
        against: Annotated[str, Query(max_length=10, pattern=r"^(current|[1-9][0-9]{0,8})$")] = "current",
        include: Annotated[Literal["same"] | None, Query()] = None,
    ) -> JSONResponse:
        """The parts that differ between a version and another one, or the document as it is now; `include=same` gives
        the others too."""
        raise not_built("Comparing versions")

    @router.post(
        "/{document_id}/restore",
        name="restore_written",
        response_model=Envelope[WrittenRestored],
        responses={409: CHANGED},
        dependencies=[person_scope()],
    )
    async def restore_written(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, body: RestoreIn, who: Caller
    ) -> JSONResponse:
        """Adds a version equal to an earlier one; nothing is removed. Safe to repeat. 409 `changed_since` when
        `baseRevision` is not the newest, 404 `version_not_found`."""
        found = await history.restore(who, document_id, body)
        return ok(found.model_dump(mode="json", by_alias=True))

    return router
