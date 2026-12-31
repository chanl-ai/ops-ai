# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""/v1/files/written: documents, decks and sheets made of pieces. A service calls these routes only with the scope
`files:letters` and for a person, named by a valid acting-for token (`person_scope`): that person's cells decide and
that person is the author. A service call with nobody behind it is refused.

A route, a field or a parameter that is declared and not built answers 503 `unavailable`, so a caller never takes a
value that was ignored for one that was applied."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse

from ops_contracts.pieces import ItemKind
from ops_files.app import Caller, IdempotencyKey, person_scope
from ops_files.models import MAX_NUMBER, NO_CONTROL
from ops_files.tenant_files import TenantFiles
from ops_files.written import WrittenItems
from ops_files.written_history import WrittenHistory
from ops_files.written_models import (
    INVALID,
    STALE,
    ChatNumber,
    ContextIn,
    WrittenChanges,
    WrittenContext,
    WrittenDeleted,
    WrittenEdited,
    WrittenEditIn,
    WrittenIn,
    WrittenItem,
    WrittenList,
    WrittenTurns,
    WrittenUndeleted,
)
from ops_identity.fastapi import CurrentCaller
from ops_service_kit.errors import Forbidden, ServiceUnavailable
from ops_service_kit.http import PUBLIC_MARK, Envelope, ok
from ops_service_kit.listing import ListQuery

DocumentId = Annotated[str, Path(pattern=NO_CONTROL)]
# Kept out of the SDKs and the CLI: only another service calls these.
INTERNAL = {PUBLIC_MARK: "internal"}


def not_built(what: str) -> ServiceUnavailable:
    return ServiceUnavailable(f"{what} is not built yet.")


def _refuse_people(p: CurrentCaller) -> None:
    if p.kind != "service":
        raise Forbidden("Only a service records this.", code="scope_required")


# Beside `person_scope`: the service still acts for a person, but a person cannot call the route themselves.
SERVICES_ONLY = Depends(_refuse_people)


def written_router(files: TenantFiles) -> APIRouter:
    items = WrittenItems(files)
    history = WrittenHistory(files)
    router = APIRouter(prefix="/v1/files/written", tags=["files"])

    @router.post(
        "",
        name="create_written",
        status_code=201,
        response_model=Envelope[WrittenItem],
        responses={422: INVALID},
        dependencies=[person_scope()],
    )
    async def create_written(  # pyright: ignore[reportUnusedFunction]
        body: WrittenIn, who: Caller, idempotency_key: IdempotencyKey = None
    ) -> JSONResponse:
        """A new item at revision 1. 422 names a piece that is not well formed or not one the kind holds. A repeat
        with the same Idempotency-Key and body answers that item as it is now. The key with another body is 409, with
        the item it made in `error.details.documentId`, or `error.details.deleted` true once that item is deleted."""
        made = await items.create(who, body, idempotency_key=idempotency_key)
        return ok(made.model_dump(mode="json", by_alias=True), 201)

    @router.get(
        "",
        name="list_written",
        response_model=Envelope[WrittenList],
        dependencies=[person_scope()],
    )
    async def list_written(  # pyright: ignore[reportUnusedFunction]
        who: Caller,
        q: ListQuery,
        *,
        kind: Annotated[list[ItemKind] | None, Query()] = None,
        owner: Annotated[str | None, Query(max_length=320, pattern=NO_CONTROL, deprecated=True)] = None,
        ids: Annotated[str | None, Query(max_length=4000, pattern=NO_CONTROL)] = None,
        thread_id: Annotated[str | None, Query(alias="threadId", max_length=128, pattern=NO_CONTROL)] = None,
        deleted: Annotated[bool, Query()] = False,
    ) -> JSONResponse:
        """The reader's items, the last written first. `search` matches the title and `kind` narrows the list. `ids`
        is a comma-separated list, `threadId` gives a chat's items in the order of its tabs, and `deleted` gives the
        items that can still be brought back, each with its real title so the owner can tell which to take."""
        if ids is not None or thread_id is not None:
            raise not_built("Listing by ids or by chat")
        listed = await items.items(who, q, kinds=kind, owner=owner, deleted=deleted)
        return ok(listed.model_dump(mode="json", by_alias=True))

    # The fixed paths come before /{document_id}, which would take them for an id.
    @router.post(
        "/context",
        name="read_written_context",
        response_model=Envelope[WrittenContext],
        dependencies=[person_scope()],
    )
    async def read_written_context(body: ContextIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A chat's items in one call: each one's number, title and version, and as much of their text as the budget
        takes, the chosen parts first, then the open item. It only reads."""
        raise not_built("Reading a chat's items together")

    @router.get(
        "/turns",
        name="list_written_turns",
        response_model=Envelope[WrittenTurns],
        dependencies=[person_scope()],
    )
    async def list_written_turns(  # pyright: ignore[reportUnusedFunction]
        who: Caller, ids: Annotated[str, Query(min_length=1, max_length=4000, pattern=NO_CONTROL)]
    ) -> JSONResponse:
        """What each reply in `ids`, a comma-separated list, changed: one entry per reply and item."""
        found = await history.turns(who, ids.split(","))
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.get(
        "/{document_id}",
        name="get_written",
        response_model=Envelope[WrittenItem],
        dependencies=[person_scope()],
    )
    async def get_written(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId,
        who: Caller,
        *,
        version: Annotated[int | None, Query(ge=1, le=MAX_NUMBER)] = None,
        pieces: Annotated[str | None, Query(max_length=4000, pattern=NO_CONTROL)] = None,
        outline: Annotated[bool, Query()] = False,
        revision: Annotated[int | None, Query(ge=1, le=MAX_NUMBER, deprecated=True)] = None,
    ) -> JSONResponse:
        """The item as it is now. `version` gives it as that version left it, `pieces` only those, comma-separated,
        and `outline` the pieces' first words in place of the pieces."""
        if pieces is not None or outline:
            raise not_built("Reading chosen pieces or an outline")
        found = await items.get(who, document_id, revision=revision, version=version)
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.get(
        "/{document_id}/changes",
        name="get_written_changes",
        response_model=Envelope[WrittenChanges],
        dependencies=[person_scope()],
    )
    async def get_written_changes(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, who: Caller, since: Annotated[int, Query(ge=1, le=MAX_NUMBER)]
    ) -> JSONResponse:
        """The parts written after revision `since`, and every id in order; a part whose id is not there is gone."""
        found = await items.changes(who, document_id, since)
        return ok(found.model_dump(mode="json", by_alias=True))

    @router.post(
        "/{document_id}/edits",
        name="edit_written",
        response_model=Envelope[WrittenEdited],
        responses={409: STALE, 422: INVALID},
        dependencies=[person_scope()],
    )
    async def edit_written(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, body: WrittenEditIn, who: Caller
    ) -> JSONResponse:
        """Applies `ops` (ops_contracts.pieces) to the newest revision, all or none. 409 `stale_piece`, with the
        revision and those pieces as they are now, when a piece the call names was written after `baseRevision`. 422
        names an operation that cannot apply and why."""
        if body.thread_id is not None:
            raise not_built("Recording the chat of an edit")
        saved = await items.edit(who, document_id, body)
        return ok(saved.model_dump(mode="json", by_alias=True))

    # No service scope on these two: only the person themselves deletes and brings back.
    @router.delete("/{document_id}", name="delete_written", response_model=Envelope[WrittenDeleted])
    async def delete_written(document_id: DocumentId, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Deletes the item, which can be brought back until `restorableUntil`. 409 `held`."""
        gone = await items.delete(who, document_id)
        return ok(gone.model_dump(mode="json", by_alias=True))

    @router.post("/{document_id}/undelete", name="undelete_written", response_model=Envelope[WrittenUndeleted])
    async def undelete_written(document_id: DocumentId, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Brings back a deleted item. Safe to repeat. 404 `item_deleted` once it has been removed."""
        back = await items.undelete(who, document_id)
        return ok(back.model_dump(mode="json", by_alias=True))

    @router.put(
        "/{document_id}/chats/{thread_id}",
        name="note_written_chat",
        response_model=Envelope[ChatNumber],
        dependencies=[person_scope(), SERVICES_ONLY],
        openapi_extra=INTERNAL,
    )
    async def note_written_chat(  # pyright: ignore[reportUnusedFunction]
        document_id: DocumentId, thread_id: DocumentId, who: Caller
    ) -> JSONResponse:
        """Records that a chat used the item and answers the item's number among the person's tabs in that chat. Each
        person's numbers are their own, so a gap says nothing of another's item. Safe to repeat."""
        raise not_built("Recording a chat's documents")

    return router
