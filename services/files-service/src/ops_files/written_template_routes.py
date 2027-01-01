# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""/v1/files/written/templates: the team's templates. A service lists and composes them, and saves a person's own
document as one, for that person: with the scope `files:letters` and a valid acting-for token (`person_scope`), and
that person's cells decide. The other routes are a person's only."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query
from fastapi.responses import JSONResponse

from ops_contracts.pieces import ItemKind
from ops_files.app import Caller, person_scope
from ops_files.models import MAX_NUMBER, NO_CONTROL
from ops_files.store.templates import TemplateStore
from ops_files.tenant_files import TenantFiles
from ops_files.written_models import (
    INVALID,
    TEMPLATE_HELD,
    TYPED,
    Composed,
    ComposeIn,
    SaveAsTemplate,
    TemplateChange,
    TemplateDeleted,
    TemplateList,
    TemplateOne,
    TemplateReplace,
    TemplatesImport,
    TemplatesImported,
    TemplateSource,
    TemplateWrite,
)
from ops_files.written_templates import WrittenTemplates
from ops_identity.fastapi import CurrentCaller
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import Envelope, ok
from ops_service_kit.listing import ListQuery

TemplateId = Annotated[str, Path(max_length=64, pattern=NO_CONTROL)]


def written_template_router(files: TenantFiles, rows: TemplateStore) -> APIRouter:
    templates = WrittenTemplates(files, rows)
    router = APIRouter(prefix="/v1/files/written", tags=["files"])

    @router.get(
        "/templates",
        name="list_templates",
        response_model=Envelope[TemplateList],
        dependencies=[person_scope()],
    )
    async def list_templates(  # pyright: ignore[reportUnusedFunction]
        who: Caller, q: ListQuery, *, kind: Annotated[list[ItemKind] | None, Query()] = None
    ) -> JSONResponse:
        """The team's templates by name, or the other way with `sortBy` name and `sortOrder` desc. `search`
        matches the name and the description, and `kind` narrows the list. `can` says whether the reader may add
        one, and on each row whether they may change or delete it."""
        return ok((await templates.items(who, q, kinds=kind)).model_dump(mode="json", by_alias=True))

    @router.post(
        "/templates",
        name="create_template",
        status_code=201,
        response_model=Envelope[TemplateOne],
        responses={422: INVALID},
    )
    async def create_template(body: TemplateWrite, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Adds a template to the team. 409 `name_taken` when the team has one of that name, which also answers the
        same request sent twice. 422 when a document could not be made from it. Who may publish documents."""
        return ok((await templates.create(who, body)).model_dump(mode="json", by_alias=True), 201)

    @router.post(
        "/templates/import",
        name="import_templates",
        response_model=Envelope[TemplatesImported],
        responses={422: INVALID},
    )
    async def import_templates(body: TemplatesImport, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Gives the team templates that keep their own ids, all or none of them. One the team has is brought up to a
        newer version, unless the team changed it: then it stays. Who may publish documents."""
        return ok((await templates.take(who, body)).model_dump(mode="json", by_alias=True))

    @router.get("/templates/{template_id}", name="get_template", response_model=Envelope[TemplateOne])
    async def get_template(  # pyright: ignore[reportUnusedFunction]
        template_id: TemplateId, who: Caller, *, version: Annotated[int | None, Query(ge=0, le=MAX_NUMBER)] = None
    ) -> JSONResponse:
        """One template with its parts. 409 `template_changed` when `version` is not the one offered."""
        return ok((await templates.one(who, template_id, version)).model_dump(mode="json", by_alias=True))

    @router.get("/templates/{template_id}/source", name="get_template_source", response_model=Envelope[TemplateSource])
    async def get_template_source(  # pyright: ignore[reportUnusedFunction]
        template_id: TemplateId, who: Caller
    ) -> JSONResponse:
        """One template as it is stored, to change and send back, or to import into another team."""
        return ok((await templates.source(who, template_id)).model_dump(mode="json", by_alias=True))

    @router.put(
        "/templates/{template_id}",
        name="replace_template",
        response_model=Envelope[TemplateOne],
        responses={422: INVALID},
    )
    async def replace_template(  # pyright: ignore[reportUnusedFunction]
        template_id: TemplateId, body: TemplateReplace, who: Caller
    ) -> JSONResponse:
        """Writes the whole template over the version last read, which its source names, so a source can be sent
        back as it came. 409 `template_changed` when it moved on, and `name_taken` when another has the name. Its
        kind stays. Documents made from it before keep their words. Who may publish documents."""
        return ok((await templates.replace(who, template_id, body)).model_dump(mode="json", by_alias=True))

    @router.patch(
        "/templates/{template_id}",
        name="change_template",
        response_model=Envelope[TemplateOne],
        responses={409: TEMPLATE_HELD},
    )
    async def change_template(  # pyright: ignore[reportUnusedFunction]
        template_id: TemplateId, body: TemplateChange, who: Caller
    ) -> JSONResponse:
        """Gives the template a new name, a new description or both; the rest stays. `baseVersion` is the version
        last read: 409 `template_changed` when it moved on, and `name_taken` when another has the name. Who may
        publish documents."""
        return ok((await templates.change(who, template_id, body)).model_dump(mode="json", by_alias=True))

    @router.delete(
        "/templates/{template_id}",
        name="delete_template",
        response_model=Envelope[TemplateDeleted],
        responses={409: TEMPLATE_HELD},
    )
    async def delete_template(  # pyright: ignore[reportUnusedFunction]
        template_id: TemplateId, who: Caller, version: Annotated[int, Query(ge=0, le=MAX_NUMBER)]
    ) -> JSONResponse:
        """Deletes the template for good. `version` is the one last read; 409 `template_changed` when it moved on.
        Documents made from it stay as they are. Who may publish documents."""
        return ok((await templates.delete(who, template_id, version)).model_dump(mode="json", by_alias=True))

    @router.post(
        "/templates/{template_id}/compose",
        name="compose_template",
        response_model=Envelope[Composed],
        responses={422: INVALID},
        dependencies=[person_scope()],
    )
    async def compose_template(  # pyright: ignore[reportUnusedFunction]
        template_id: TemplateId, body: ComposeIn, who: Caller
    ) -> JSONResponse:
        """The body to make a document from this template with, to send to `POST /v1/files/written`. Saves
        nothing."""
        return ok((await templates.compose(who, template_id, body)).model_dump(mode="json", by_alias=True))

    @router.post(
        "/{item_id}/save-as-template",
        name="save_as_template",
        dependencies=[person_scope()],
        status_code=201,
        response_model=Envelope[TemplateOne],
        responses={409: TEMPLATE_HELD, 422: TYPED},
    )
    async def save_as_template(  # pyright: ignore[reportUnusedFunction]
        item_id: Annotated[str, Path(max_length=64, pattern=NO_CONTROL)],
        body: SaveAsTemplate,
        who: Caller,
        caller: CurrentCaller,
    ) -> JSONResponse:
        """Adds a template made from your own document, which stays as it is. Its facts become questions with no
        answer, and its pictures and the figures of its charts and tables are left out; other words are kept, the
        names of a table's rows and columns among them. 422 `literal_values` lists where a fact's value is still
        typed, and nothing is saved until `confirm`. 409 `name_taken` names the template that has the name; send
        its `id` and `version` in `replaces` to write over it, and a `description` left out stays. 409
        `template_changed` when that one moved on. Who may publish documents. A service
        acting for a person sends neither `replaces` nor `confirm` (403 `scope_required`): the person does those from
        the document's own page."""
        if caller.kind == "service" and (body.replaces is not None or body.confirm):
            raise Forbidden(
                "Writing over a template, or keeping typed values, is done by the person on the document's own page.",
                code="scope_required",
            )
        return ok((await templates.save_as(who, item_id, body)).model_dump(mode="json", by_alias=True), 201)

    return router
