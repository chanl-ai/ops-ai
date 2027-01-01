# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""documents-service's HTTP API: extractions and their corrections under /v1/documents, document types,
versions, samples and test runs under /v1/document-types, and the purge a file-deleted workflow calls. The shapes are
the ones files-service served, so a caller changes only its base URL.

People act in the team their sign-in selected, checked with `can()` on the `documents` area; services act in the team
their token names and need the matching `documents:<action>` scope."""

from __future__ import annotations

import asyncio
import time
import tomllib
from collections.abc import AsyncGenerator, Callable, Coroutine, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from ops_access import can
from ops_documents.agents_client import TypeUses
from ops_documents.document_types import DocumentTypes, protected_by
from ops_documents.errors import (
    CreateNotAllowedError,
    DocumentsError,
    DocumentTypeMissingError,
    FileMissingError,
    FileNotReadyError,
    IdempotencyConflictError,
    InvalidRequestError,
    PageOutOfRangeError,
    PolicyUnreadError,
    RequiredFieldsEmptyError,
    StateError,
)
from ops_documents.exports import Exports, exports_router
from ops_documents.extraction import Extractor
from ops_documents.files import Who
from ops_documents.jobs_routes import jobs_router
from ops_documents.masking import (
    ANCHOR_HIDDEN,
    NO_FIELDS,
    anchor_hidden,
    masked_layout,
    masked_reading,
    seen,
)
from ops_documents.models import (
    Classification,
    ClassifyIn,
    ConfirmIn,
    CorrectionIn,
    CorrectionsIn,
    DocumentType,
    DocumentTypeExamples,
    DocumentTypeIn,
    DocumentTypeList,
    DocumentTypePrompt,
    DocumentTypeTry,
    DocumentTypeTryIn,
    DocumentTypeVersion,
    DocumentTypeVersionIn,
    Extraction,
    ExtractionRequest,
    FileReading,
    Layout,
    LayoutIn,
    Purged,
    PurgeIn,
    ReadFiles,
    ReadingCost,
    ReadingIn,
    RowAddIn,
    RowRemoveIn,
    Sample,
    SampleIn,
    Split,
    SplitDifferences,
    SplitIn,
    SplitMoveIn,
    TemplateOffer,
    TemplateSuggestIn,
    TemplateSuggestion,
    TestEstimate,
    TestRun,
    TryEstimate,
)
from ops_documents.readings import Readings, settings_of
from ops_documents.renditions import DRAWN
from ops_documents.splits import Splits
from ops_documents.store import (
    DocumentTypesStore,
    ExtractionsStore,
    NameTakenError,
    ReadingsStore,
    SplitsStore,
    TemplateCopies,
    TriesStore,
)
from ops_documents.store.jobs import heartbeats as job_beats
from ops_documents.store.metadata import reachable
from ops_documents.templates import templates_router
from ops_documents.tools_client import PluginTemplates
from ops_documents.tries import MAX_READ_FILES, MAX_TRY_FILES, Tries
from ops_extract import page_images, shapes
from ops_extract.layout import layout_of
from ops_identity import Auth, CurrentCaller, Principal, install_auth
from ops_identity.fastapi import Tx
from ops_ingest.reading import OcrMode, ocr_installed
from ops_service_kit.background import BackgroundHealthOut
from ops_service_kit.errors import ApiError, Conflict, Forbidden, NotFound, ServiceUnavailable, ValidationFailed
from ops_service_kit.http import (
    Envelope,
    ListResult,
    Out,
    error_body,
    error_responses,
    install_error_handlers,
    ok,
    operation_id,
)
from ops_service_kit.listing import ListQuery
from ops_service_kit.logging import get_logger
from ops_service_kit.settings import Settings
from ops_store import background as background_tasks
from ops_store import isolation
from ops_store.background import LOCAL as LOCAL_BEATS
from ops_store.background import report as background_report

log = get_logger(__name__)

# The longest side of a page image asked for at low detail.
LOW_DETAIL_SIDE = 512


def may_correct(who: Who) -> None:
    """Every correction route's one refusal: documents.edit in the extraction's team, read from can() into `edits`."""
    if not who.edits:
        raise CreateNotAllowedError("Your role in this team cannot correct documents.")


class Health(Out):
    """200 ok, or degraded with the reason: 503 when the database is out of reach, 200 when only OCR is missing."""

    status: Literal["ok", "degraded"]
    reason: Literal["database", "ocr"] | None = None


def _status(e: DocumentsError) -> ApiError:
    message = str(e) or type(e).__name__
    if isinstance(e, DocumentTypeMissingError):
        return NotFound("Document type")
    if isinstance(e, FileMissingError):
        return NotFound("File")
    if isinstance(e, CreateNotAllowedError):
        return Forbidden(message, code="role_required")
    if isinstance(e, RequiredFieldsEmptyError):
        # Told apart from a stale revision (code conflict) by its code, with every empty required key.
        return Conflict(message, code="required_fields_empty", details={"fields": e.fields})
    if isinstance(e, FileNotReadyError | StateError | IdempotencyConflictError):
        return Conflict(message)
    if isinstance(e, PageOutOfRangeError):
        return ValidationFailed(message, code="page_out_of_range")
    if isinstance(e, InvalidRequestError):
        return ValidationFailed(message)
    if isinstance(e, PolicyUnreadError):
        return ServiceUnavailable(message, code="policy_unread")
    return ApiError(message)


def service_scope(action: str, *, services_only: bool = False, also: str | None = None) -> Any:
    """Opens a route to services holding `documents:<action>`, and `documents:<also>` where it does two things;
    `services_only` refuses people."""

    def mark(request: Request) -> None:
        request.state.documents_action = action
        request.state.documents_also = also
        request.state.documents_services_only = services_only

    return Depends(mark)


async def who(p: CurrentCaller, request: Request) -> Who:
    action: str | None = getattr(request.state, "documents_action", None)
    if p.kind == "service":
        if action is None:
            raise Forbidden("This route does not take service tokens.", code="scope_required")
        if not p.tenant_id:
            raise Forbidden("The service token names no tenant.", code="tenant_required")
        needed = [a for a in (action, getattr(request.state, "documents_also", None)) if a]
        for lacking in (a for a in needed if f"documents:{a}" not in p.scopes):
            raise Forbidden(f"This service token does not hold the documents:{lacking} scope.", code="scope_required")
        if not p.team_id:
            raise Forbidden("A service token for a team's documents names that team.", code="team_required")
        can(p, "documents", action, team=p.team_id, what="documents")
        return Who(tenant_id=p.tenant_id, team=p.team_id, actor=p.sub)
    if getattr(request.state, "documents_services_only", False):
        raise Forbidden("Only a service does this.", code="scope_required")
    if not p.team_id:
        raise Forbidden("Choose a team to work with documents in.", code="team_required")
    if action is not None:
        can(
            p,
            "documents",
            "view" if action == "view" else "run" if action == "run" else "view",
            team=p.team_id,
            what="documents",
        )
    return Who(
        tenant_id=p.tenant_id,
        team=p.team_id,
        actor=p.email or p.sub,
        creates=_holds(p, "create"),
        edits=_holds(p, "edit"),
        manages=_holds(p, "manage"),
        person=p,
    )


def _holds(p: Principal, action: str) -> bool:
    try:
        can(p, "documents", action, team=p.team_id, what="documents")
    except Forbidden:
        return False
    return True


Caller = Annotated[Who, Depends(who)]
IdempotencyKey = Annotated[
    str | None, Header(alias="Idempotency-Key", description="A retry with the same key reads the same extraction.")
]


# The service's budgets.toml: its GET statement budgets, and the per-page reading estimate rows.
BUDGETS = Path(__file__).resolve().parents[2] / "budgets.toml"


def reading_costs() -> list[tuple[str, str]]:
    """(tier, per-page estimate) for fast and accurate, from budgets.toml's reading-cost rows; read once at startup, so
    a missing row stops the service at boot rather than on the first ask."""
    rows = tomllib.loads(BUDGETS.read_text())
    return [(tier, str(rows[f"reading-cost {tier}"]["per_page"])) for tier in ("fast", "accurate")]


def create_documents_app(
    *,
    engine: Any,
    extractor: Extractor,
    document_types: DocumentTypes,
    auth: Auth | None = None,
    readings: Readings | None = None,
    plugin_templates: PluginTemplates | None = None,
    type_uses: TypeUses | None = None,
    background: Sequence[Callable[[], Coroutine[Any, Any, None]]] = (),
    splits: Splits | None = None,
    exports: Exports | None = None,
) -> FastAPI:
    """`extractor` and `document_types` read bytes through files-service as the caller's team; `auth` resolves
    callers through ops_identity, by default from Settings for audience "documents". `readings` serves the reading
    and layout routes, by default the extractor's own, else a store on `engine`. `plugin_templates` reads the team's
    plugin templates from tools-service for /v1/templates; without it those routes answer 503. `type_uses` asks
    agents-service which workflows read a type before it is deleted; without it (a test app) the delete does not ask.
    `splits` splits packets into their documents, by default on `engine` with `extractor` reading each."""
    config = Settings()
    reading_cost_rows = reading_costs()
    readings = (
        readings or extractor.readings or Readings(extractor.files, ReadingsStore(engine), models=extractor.models)
    )
    splits = splits or Splits(SplitsStore(engine), extractor)
    # Registers the tries' job on the extractor's runner, so a try cut off by a stop is picked up with the readings.
    tries = Tries(TriesStore(engine), document_types, extractor)

    async def kept(start: Callable[[], Coroutine[Any, Any, None]]) -> None:
        # Each process reports its own failures on /health/background; one that still escapes is logged here, so it
        # never cancels the group, which would stop the server and the other processes with it.
        try:
            await start()
        except Exception as e:
            log.warning("documents_background_stopped", error=f"{type(e).__name__}: {e}"[:500])

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        # The supervisor every queued reading, extraction and test run starts on; leaving it cancels what still runs.
        async with background_tasks.supervisor():
            # Readings, extractions and test runs queued or running when the process stopped run again.
            if exports is not None:
                exports.register()
            await readings.resume()
            await extractor.resume()
            await document_types.resume()
            await splits.resume()
            # Work that runs beside the server, such as the service event relay, on one TaskGroup: leaving it cancels
            # each process and waits for it, so none outlives the server.
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(kept(start)) for start in background]
                try:
                    yield
                finally:
                    for task in tasks:
                        task.cancel()

    app = FastAPI(
        title="documents-service", version="0.1.0", lifespan=lifespan, generate_unique_id_function=operation_id
    )
    install_error_handlers(app)
    install_auth(app, auth or Auth.from_settings(config, audience="documents"))
    if config.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(config.cors_origins),
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Content-Type", "Accept", "Authorization", "X-API-Key", "X-Team-Id", "Idempotency-Key"],
            max_age=600,
        )

    @app.exception_handler(DocumentsError)
    async def documents_error(request: Request, e: DocumentsError) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        api = _status(e)
        body = error_body(api.status, api.code, api.message, row=api.row)
        if api.details:
            body["error"]["details"] = api.details
        return JSONResponse(body, status_code=api.status)

    errors = error_responses({409: "Not ready or already in another state"})

    @app.get(
        "/health",
        name="get",
        tags=["health"],
        response_model=Health,
        response_model_exclude_none=True,
        responses={503: {"model": Health}},
    )
    async def health(response: Response) -> Health:  # pyright: ignore[reportUnusedFunction]
        if not await reachable(engine):
            response.status_code = 503
            return Health(status="degraded", reason="database")
        if not ocr_installed():
            # Text files still read; every scanned page fails with "OCR not installed" until Tesseract is there.
            return Health(status="degraded", reason="ocr")
        return Health(status="ok")

    @app.get("/health/background", name="background", tags=["health"], response_model=BackgroundHealthOut)
    async def health_background() -> BackgroundHealthOut:  # pyright: ignore[reportUnusedFunction]
        """This service's background processes and their state; counts and error types only, no record's data. The
        job claim loops beat to the database, so this answer covers every server's."""
        beats = [*await LOCAL_BEATS.read(), *await job_beats(engine).read()]
        return BackgroundHealthOut.model_validate({"processes": background_report(beats, "documents", time.time())})

    def found(value: Any, what: str) -> Any:
        if value is None:
            raise NotFound(what)
        return value

    # A route that reads or writes only rows, or asks files-service or tools-service before its first row, takes `Tx`:
    # one transaction, opened at its first row. A route that reads a row and then asks another service or the model,
    # or saves a row a background task then picks up, keeps a transaction per store call, so none is open while the
    # other service works and the task finds its row committed.
    docs = APIRouter(prefix="/v1/documents", tags=["documents"], responses=errors)

    @docs.post(
        "/extractions",
        response_model=Envelope[Extraction],
        responses={
            202: {"model": Envelope[Extraction], "description": "Queued; poll GET /v1/documents/extractions/{id}"}
        },
        dependencies=[service_scope("run")],
    )
    async def extract(body: ExtractionRequest, who: Caller, idempotency_key: IdempotencyKey = None) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A file's fields by the schema or a document type, each with value, confidence, page, quote and
        needsReview against the field's, the schema's and the workspace floor. Up to 5 pages and 5 MB the answer comes
        at once; a larger file answers 202 with the extraction's id to poll."""
        request = body.model_dump(mode="json", by_alias=True, exclude={"file_id"})
        status, answer = await extractor.ask(who, body.file_id, request, idempotency_key=idempotency_key)
        return ok(answer, status)

    @docs.get("/extractions", response_model=Envelope[ListResult[Extraction]], dependencies=[service_scope("view")])
    async def file_extractions(  # pyright: ignore[reportUnusedFunction]
        who: Caller,
        _: Tx,
        q: ListQuery,
        file_id: str = Query(alias="fileId", min_length=1, max_length=64),
    ) -> JSONResponse:
        """A file's extractions by the caller's team on the shared list contract, newest first; a file the team
        cannot see is 404. A person in a team that masks personal data reads every value masked."""
        # Before the first row: the policy is platform-service's, and this route's transaction opens at its first row.
        return ok(await extractor.for_file(who, file_id, q, masked=await extractor.sees_masked(who)))

    @docs.post("/classifications", response_model=Envelope[Classification], dependencies=[service_scope("run")])
    async def classify_file(body: ClassifyIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Which of the team's document types the file is, by the model over each type's name and description; typeId
        null and needsReview when none fits or the model is less sure than the floor. A person in a team that masks
        personal data reads the reason masked."""
        mask = await extractor.sees_masked(who)
        file = await extractor.files.readable(who, body.file_id)
        found = await extractor.classify(who, file, ocr=body.ocr)
        return ok(seen("Classification", found, NO_FIELDS) if mask else found)

    @docs.post(
        "/readings",
        response_model=Envelope[FileReading],
        responses={
            202: {"model": Envelope[FileReading], "description": "Queued; poll GET /v1/documents/readings/{fileId}"}
        },
        dependencies=[service_scope("run")],
    )
    async def ask_reading(body: ReadingIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The file's reading: every page's text in reading order, blocks with boxes, words with confidence, form
        fields and OCR quality. Answered at once when it is stored, or when the file is small (5 pages and 5 MB) with no
        page to OCR; otherwise 202 with its status, and reading.finished or reading.failed when it ends. A person in a
        team that masks personal data reads the text, blocks, cells, words and form field values masked."""
        # Before the reading is asked for: the policy is platform-service's, and no row is held while it answers.
        mask = await extractor.sees_masked(who)
        status, answer = await readings.ask(
            who, body.file_id, settings_of(body.ocr, body.language), pictures=body.picture_sensitivity
        )
        return ok(masked_reading(answer) if mask else answer, status)

    @docs.get("/readings/{file_id}", response_model=Envelope[FileReading], dependencies=[service_scope("view")])
    async def get_reading(  # pyright: ignore[reportUnusedFunction]
        file_id: str,
        who: Caller,
        *,
        _: Tx,
        ocr: OcrMode = "auto",
        language: str = Query("eng", min_length=2, max_length=64, pattern=r"^[A-Za-z_]+(\+[A-Za-z_]+)*$"),
        page: int | None = Query(None, ge=1),
        picture_sensitivity: str | None = Query(
            None, alias="pictureSensitivity", pattern="^(public|internal|confidential|restricted)$"
        ),
    ) -> JSONResponse:
        """The reading as it is now, with every page or the one asked for once done; status none when never asked
        for. A file the team cannot see is 404, whoever else holds its bytes. `pictureSensitivity` names the same
        reading the POST asked for. A person in a team that masks personal data reads the text, blocks, cells, words
        and form field values masked and no page Markdown, and `markdownWithheld` says why."""
        # Before the first row, as the list of extractions asks: this route's transaction opens at its first row.
        mask = await extractor.sees_masked(who)
        answer = await readings.get(
            who, file_id, settings_of(ocr, language), withhold=mask, page=page, pictures=picture_sensitivity
        )
        return ok(masked_reading(answer, one_page=page is not None) if mask else answer)

    @docs.get(
        "/readings/{file_id}/pages/{number}/image",
        response_class=Response,
        responses={
            200: {
                "content": {"image/png": {"schema": {"type": "string", "format": "binary"}}},
                "description": "The page drawn as a PNG",
            }
        },
        dependencies=[service_scope("view")],
    )
    async def page_image(  # pyright: ignore[reportUnusedFunction]
        file_id: str,
        number: int,
        who: Caller,
        detail: Literal["low", "high"] = "high",
    ) -> Response:
        """One page drawn as an image, on request and never stored: 150 DPI, longest side 1,600 pixels (512 at low)."""
        file = await extractor.files.readable(who, file_id)
        data, mime = await extractor.files.read(who, file), file.mime
        if file.mime in DRAWN:
            # A Word file or deck has pages only as drawn into its PDF.
            kept = await readings.store.rendition(who.team, file.digest or "") if readings.renditions else None
            pdf = await readings.renditions.read(who, kept) if readings.renditions and kept else None
            if pdf is None:
                raise NotFound(f"Page {number}")
            data, mime = pdf, "application/pdf"
        drawn = await asyncio.to_thread(page_images.render, data, mime, [number])
        if number not in drawn:
            raise NotFound(f"Page {number}")
        image = drawn[number]
        if detail == "low":
            image = image.copy()
            image.thumbnail((LOW_DETAIL_SIDE, LOW_DETAIL_SIDE))
        return Response(page_images.whole(number, image).png, media_type="image/png")

    @docs.post("/layout", response_model=Envelope[Layout], dependencies=[service_scope("run")])
    async def compute_layout(body: LayoutIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The file's layout: pages, blocks in reading order with table cells, and words with confidence, boxes as
        fractions of the page. Drawn from the file's reading, read on the first ask and kept. A person in a team that
        masks personal data reads the blocks, cells and words masked."""
        mask = await extractor.sees_masked(who)
        file = await extractor.files.readable(who, body.file_id)
        found = layout_of(await readings.of(who, file, settings_of(body.ocr)))
        return ok(masked_layout(found) if mask else found)

    @docs.get("/layout/{file_id}", response_model=Envelope[Layout | None], dependencies=[service_scope("view")])
    async def get_layout(  # pyright: ignore[reportUnusedFunction]
        file_id: str,
        who: Caller,
        _: Tx,
        page: int | None = Query(None, ge=1),
        ocr: bool = False,
    ) -> JSONResponse:
        """The layout already read for the file, or one page of it; null until POST /v1/documents/layout reads it.
        A file the team cannot see is 404. A person in a team that masks personal data reads it masked."""
        # Before the first row, as the reading asks: this route's transaction opens at its first row.
        mask = await extractor.sees_masked(who)
        stored = await readings.stored(who, file_id, settings_of(ocr))
        if stored is None:
            return ok(None)
        # Masked whole, then cut to the page: a page reads the same alone as in the whole layout.
        found = masked_layout(layout_of(stored)) if mask else layout_of(stored)
        return ok(_page_of(found, page) if page is not None else found)

    @docs.get("/extractions/{extraction_id}", response_model=Envelope[Extraction], dependencies=[service_scope("view")])
    async def get_extraction(extraction_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(found(await extractor.get(who, extraction_id), "Extraction"))

    @docs.patch(
        "/extractions/{extraction_id}/fields/{key}",
        response_model=Envelope[Extraction],
        dependencies=[service_scope("edit")],
        responses=error_responses(
            {
                404: "No such extraction for the team",
                409: "The extraction changed since `revision`, or is not done",
                400: "No such field, cell, row or column",
            }
        ),
    )
    async def correct_field(extraction_id: str, key: str, body: CorrectionIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A checker's value for one field, or for the leaf or cell `path` names under it; the original value and
        confidence are kept beside it, and the checks and the verdict are worked out again. 409 when the extraction
        changed since `revision`."""
        may_correct(who)
        changed = await extractor.correct(
            who, extraction_id, key, body.value, record=body.record, path=body.path, revision=body.revision
        )
        return ok(found(changed, "Extraction"))

    @docs.post(
        "/extractions/{extraction_id}/corrections",
        response_model=Envelope[Extraction],
        dependencies=[service_scope("edit")],
        responses=error_responses(
            {
                403: "A person's token names enteredBy, or the caller may not correct documents",
                404: "No such extraction for the team",
                409: "The extraction is not done",
                400: "No such field, cell, row or column",
            }
        ),
    )
    async def correct_fields(extraction_id: str, body: CorrectionsIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Values a person typed over a read, saved at once and shown on the read as corrections naming who typed
        them; a value equal to the stored one is skipped, so a repeat adds no rows. `enteredBy` is taken only from a
        service token holding documents:edit (a workflow's Save typed values step); a person is always recorded as
        themselves. A value sent as the placeholder its stored value is shown as, to a team that masks personal data, is
        left as stored, so a record can be sent back as read with one value changed; any other placeholder, or a save of
        placeholders alone, answers 400. `checked` from a person who is shown a value of the record hidden, and types no
        value over it, answers 400: nobody marks as checked a value they do not see."""
        if body.entered_by is not None:
            if who.person is not None:
                raise Forbidden("Only a service names who typed the values.", code="entered_by_service_only")
            who = replace(who, actor=body.entered_by)
        may_correct(who)
        values = [(v.field, v.record, v.value) for v in body.corrections]
        changed = await extractor.correct_many(who, extraction_id, values, checked=body.checked)
        return ok(found(changed, "Extraction"))

    @docs.post(
        "/extractions/{extraction_id}/confirm",
        response_model=Envelope[Extraction],
        responses=error_responses(
            {
                404: "No such extraction for the team",
                409: "The extraction changed since `revision`, is not done, or a required field has no value",
                400: "No such field, cell, row or column",
            }
        ),
        dependencies=[service_scope("edit")],
    )
    async def confirm_fields(extraction_id: str, body: ConfirmIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Leaves a person checked and found right: each kept as it is, marked confirmed, and the checks and the
        verdict worked out again. 409 when the extraction changed since `revision`, and 409 `required_fields_empty`
        (`details.fields` names the keys) while a required field has no value in a read no model reply answered, or in
        any read when the team chose `every` in confirmNeedsRequired. 400 for a person in a team that masks personal
        data when a value under `paths` is hidden from them: someone who sees it confirms it."""
        may_correct(who)
        changed = await extractor.confirm(who, extraction_id, body.paths, revision=body.revision, record=body.record)
        return ok(found(changed, "Extraction"))

    @docs.post(
        "/extractions/{extraction_id}/rows",
        response_model=Envelope[Extraction],
        responses=error_responses(
            {
                404: "No such extraction for the team",
                409: "The extraction changed since `revision`, or is not done",
                400: "No such field, cell, row or column",
            }
        ),
        dependencies=[service_scope("edit")],
    )
    async def add_row(extraction_id: str, body: RowAddIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A row a reader missed, put into a list at `index`; the checks and the verdict are worked out again. 409 when
        the extraction changed since `revision`, so a repeated add with the same revision adds nothing."""
        may_correct(who)
        changed = await extractor.add_row(
            who, extraction_id, body.list_path, body.index, body.cells, revision=body.revision, record=body.record
        )
        return ok(found(changed, "Extraction"))

    @docs.post(
        "/extractions/{extraction_id}/rows/remove",
        response_model=Envelope[Extraction],
        responses=error_responses(
            {
                404: "No such extraction for the team",
                409: "The extraction changed since `revision`, or is not done",
                400: "No such field, cell, row or column",
            }
        ),
        dependencies=[service_scope("edit")],
    )
    async def remove_row(extraction_id: str, body: RowRemoveIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A row that is not on the document, removed from its list and kept as the correction's original; the checks
        and the verdict are worked out again. 409 when the extraction changed since `revision`."""
        may_correct(who)
        changed = await extractor.remove_row(
            who, extraction_id, body.list_path, body.index, revision=body.revision, record=body.record
        )
        return ok(found(changed, "Extraction"))

    @docs.get(
        "/reading-cost",
        response_model=Envelope[ReadingCost],
        dependencies=[service_scope("view")],
    )
    async def reading_cost(who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """What reading one page costs at each tier: a fixed estimate, labelled so, from budgets.toml. `teamDefault` is
        the tier the team's reads run at when nothing names one."""
        tiers = [{"tier": t, "perPage": cost, "label": "Estimate"} for t, cost in reading_cost_rows]
        return ok({"tiers": tiers, "teamDefault": await extractor.used_tier(who, None)})

    @docs.post(
        "/splits",
        status_code=202,
        response_model=Envelope[Split],
        responses=error_responses({404: "No such file for the team", 400: "No such document type in the team"}),
        dependencies=[service_scope("run")],
    )
    async def start_split(body: SplitIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Splits a file into the documents it holds, each with a team document type and its pages; poll GET
        /v1/documents/splits/{id}. Each document found with a high or medium confidence is then read with its own type;
        a low one and pages that fit no type wait for a person. A file over 200 pages fails with the reason."""
        mask = await extractor.sees_masked(who)
        split = await splits.ask(who, body.file_id, body.type_ids)
        return ok(seen("Split", split, NO_FIELDS) if mask else split, 202)

    @docs.get("/splits", response_model=Envelope[ListResult[Split]], dependencies=[service_scope("view")])
    async def file_splits(  # pyright: ignore[reportUnusedFunction]
        who: Caller,
        _: Tx,
        q: ListQuery,
        file_id: str = Query(alias="fileId", min_length=1, max_length=64),
    ) -> JSONResponse:
        """A file's splits by the caller's team on the shared list contract, newest first. `current` is false on a
        split of an earlier version of the file. A person who may not read the file is refused as Files refuses them
        (403 or 404). A person in a team that masks personal data reads each quote masked."""
        mask = await extractor.sees_masked(who)
        page = await splits.for_file(who, file_id, q)
        if mask:
            page["data"] = [seen("Split", split, NO_FIELDS) for split in page["data"]]
        return ok(page)

    @docs.get("/splits/{split_id}", response_model=Envelope[Split], dependencies=[service_scope("view")])
    async def get_split(split_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The split as it is now: its documents, each with its pages, confidence and the read shown for it. A person
        who may not read the split's file is refused as Files refuses them (403 or 404). A person in a team that masks
        personal data reads each document's quote masked, here and on the split's other routes."""
        mask = await extractor.sees_masked(who)
        split = found(await splits.get(who, split_id), "Split")
        return ok(seen("Split", split, NO_FIELDS) if mask else split)

    @docs.get(
        "/splits/{split_id}/differences",
        response_model=Envelope[SplitDifferences],
        dependencies=[service_scope("view")],
    )
    async def split_differences(split_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Fields with the same key in two or more read documents of the split whose values do not agree, each value
        with its document and page. Amounts, rates and dates are compared by value and text without case and extra
        spaces; an empty field is no difference, and rows of a list are not compared. For a person in a team
        that masks personal data, a field with a value hidden from them shows no value (`masked`)."""
        return ok(found(await splits.differences(who, split_id), "Split"))

    @docs.put(
        "/splits/{split_id}/segments",
        response_model=Envelope[Split],
        responses=error_responses(
            {
                404: "No such split for the team",
                409: "The split changed since `revision`, is not done, or is of an earlier version of the file",
                422: "A page is in no document or in two, or a type is not the team's",
            }
        ),
        dependencies=[service_scope("edit")],
    )
    async def move_pages(split_id: str, body: SplitMoveIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Saves a person's partition in place of the split's: pages moved, a document started, merged or given
        another type. Only the documents it changes are read again, each keeping its earlier read shown until the new
        one finishes. People who can correct fields can fix the split (documents.edit)."""
        may_correct(who)
        asked = [s.model_dump(mode="json", by_alias=True) for s in body.segments]
        mask = await extractor.sees_masked(who)
        split = found(await splits.move(who, split_id, body.revision, asked), "Split")
        return ok(seen("Split", split, NO_FIELDS) if mask else split)

    @docs.post(
        "/splits/{split_id}/segments/{segment_id}/read",
        status_code=202,
        response_model=Envelope[Split],
        responses=error_responses(
            {
                404: "No such split or document",
                409: "The split is of an earlier version of the file",
                422: "The document has no type",
            }
        ),
        dependencies=[service_scope("edit")],
    )
    async def read_segment(split_id: str, segment_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Reads one document of the split with its type: a low-confidence one a person checked, or one whose read
        failed."""
        may_correct(who)
        mask = await extractor.sees_masked(who)
        split = found(await splits.read_segment(who, split_id, segment_id), "Split document")
        return ok(seen("Split", split, NO_FIELDS) if mask else split, 202)

    @docs.post("/purge", response_model=Envelope[Purged], dependencies=[service_scope("delete", services_only=True)])
    async def purge(body: PurgeIn, who: Caller, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Removes what the token's team derived from a deleted file: its extractions with their corrections, the
        samples naming it and what tries of a document type read from it. A workflow on the file-deleted trigger calls
        this; files-service never does. A file files-service still serves the team is refused (409), so a purge can
        never remove the reads of a live file."""
        try:
            await extractor.files.readable(who, body.file_id)
        except FileMissingError:
            pass
        except FileNotReadyError:
            raise StateError(f"{body.file_id} still exists; only a deleted file is purged") from None
        else:
            raise StateError(f"{body.file_id} still exists; only a deleted file is purged")
        removed = await extractor.store.purge(who.team, body.file_id)
        # A split's documents hold quotes from the file, so they leave with it.
        await splits.store.purge(who.team, body.file_id)
        samples = await document_types.store.purge_samples(who.team, body.file_id)
        await tries.store.purge(who.team, body.file_id)
        read = await readings.purge(who, body.file_id)
        return ok({"extractions": removed, "samples": samples, "readings": read})

    types = APIRouter(prefix="/v1/document-types", tags=["document-types"], responses=errors)
    copies = TemplateCopies(engine)

    @types.post(
        "", name="create", status_code=201, response_model=Envelope[DocumentType], dependencies=[service_scope("edit")]
    )
    async def create_type(body: DocumentTypeIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A document type and its version 1; the name is unique in the team. A person in a team that masks personal
        data reads its templates' anchor words hidden, and may not save what a hidden anchor is shown as."""
        mask = await extractor.sees_masked(who)
        try:
            asked = body.model_dump(mode="json", by_alias=True, exclude={"sample_file_id"})
            if mask and anchor_hidden(asked.get("templates")):
                raise InvalidRequestError(ANCHOR_HIDDEN)
            # The type and its version 1 in one transaction, committed before a sample asks files-service.
            async with isolation.request_transaction():
                made = await document_types.create(who, asked)
        except NameTakenError as e:
            raise Conflict(f"A document type named {body.name} or with id {body.id} exists.", code="name_taken") from e
        if body.sample_file_id:
            # A proposal saved from a read keeps the file it was read from as the type's first sample.
            await document_types.add_sample(who, str(made["id"]), {"fileId": body.sample_file_id, "expected": {}})
        return ok(seen("DocumentType", made, protected_by(made)) if mask else made, 201)

    @types.get("", name="list", response_model=Envelope[DocumentTypeList], dependencies=[service_scope("view")])
    async def list_types(who: Caller, _: Tx, q: ListQuery) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The team's types on the shared list contract, by name and searched on it, and whether the caller may add
        one (the console's New type). sortBy name or latestVersion with sortOrder sets the order; equal versions
        keep name order."""
        return ok(await document_types.page(who, q))

    @types.get("/{type_id}", name="get", response_model=Envelope[DocumentType], dependencies=[service_scope("view")])
    async def get_type(type_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The type with its versions and samples; a sample from a file the caller may not read is left out and
        counted in hiddenSamples. A person in a team that masks personal data reads each sample's expected values
        masked."""
        mask = await extractor.sees_masked(who)
        shown = found(await document_types.shown(who, type_id), "Document type")
        return ok(seen("DocumentType", shown, protected_by(shown)) if mask else shown)

    @types.delete(
        "/{type_id}", name="delete", status_code=204, response_class=Response, dependencies=[service_scope("edit")]
    )
    async def delete_type(type_id: str, who: Caller) -> Response:  # pyright: ignore[reportUnusedFunction]
        """Deletes the team's type with its versions and samples; reads already made keep their fields. 409 `in_use`
        while a workflow of the team reads it, naming each in `details.usedBy`. An app's resource row reads not added
        again once its copy is deleted."""
        # Gate: the type read in one transaction, closed before agents-service is asked; settle: the delete in another.
        async with isolation.request_transaction():
            found = await document_types.get(who, type_id)
        if found is None:
            raise NotFound(f"Document type {type_id}")
        if type_uses is not None and (users := await type_uses.of(who, type_id)):
            names = ", ".join(u["name"] for u in users)
            raise Conflict(
                f"{names} {'reads' if len(users) == 1 else 'read'} this document type. Change or remove "
                f"{'it' if len(users) == 1 else 'them'} first.",
                code="in_use",
                details={"usedBy": users},
            )
        await document_types.release_samples(who, found)
        async with isolation.request_transaction():
            if not await document_types.delete(who, type_id):
                raise NotFound(f"Document type {type_id}")
            await tries.store.drop_type(who.team, type_id)
            await copies.removed_record(type_id)
        return Response(status_code=204)

    @types.post(
        "/{type_id}/versions",
        status_code=201,
        response_model=Envelope[DocumentTypeVersion],
        dependencies=[service_scope("edit")],
    )
    async def add_version(type_id: str, body: DocumentTypeVersionIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The type's next version; earlier versions stay as they were. A person in a team that masks personal data
        reads its templates' anchor words hidden, and may not save what a hidden anchor is shown as: templates left
        out of the body are kept as they are."""
        # The policy is asked before the transaction opens: no row waits on platform-service.
        mask = await extractor.sees_masked(who)
        asked = body.asked()
        if mask and anchor_hidden(asked.get("templates")):
            raise InvalidRequestError(ANCHOR_HIDDEN)
        async with isolation.request_transaction():
            made = found(await document_types.add_version(who, type_id, asked), "Document type")
        return ok(seen("DocumentTypeVersion", made, NO_FIELDS) if mask else made, 201)

    @types.get(
        "/{type_id}/versions/{version}",
        response_model=Envelope[DocumentTypeVersion],
        dependencies=[service_scope("view")],
    )
    async def get_version(type_id: str, version: int, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """One version. A person in a team that masks personal data reads its templates' anchor words hidden."""
        mask = await extractor.sees_masked(who)
        async with isolation.request_transaction():
            shown = found(await document_types.get_version(who, type_id, version), "Document type version")
        return ok(seen("DocumentTypeVersion", shown, NO_FIELDS) if mask else shown)

    @types.get(
        "/{type_id}/versions/{version}/prompt",
        response_model=Envelope[DocumentTypePrompt],
        dependencies=[service_scope("view")],
    )
    async def get_prompt(type_id: str, version: int, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The prompt the version sends for a document: the system text, the question with its fields, instructions
        and people's corrections, and the answer's schema. A marker stands where the document goes, so it holds no
        file's text. A correction made on a file the caller may not read is left out and counted in hiddenExamples; a
        person in a team that masks personal data reads each correction hidden."""
        return ok(found(await document_types.prompt(who, type_id, version), "Document type version"))

    @types.post(
        "/{type_id}/templates/suggest",
        response_model=Envelope[TemplateSuggestion],
        dependencies=[service_scope("edit")],
    )
    async def suggest_template(type_id: str, body: TemplateSuggestIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A layout template drafted from the team's finished reads of the type, and how it reads each; nothing is
        saved until a builder posts it as a new version. A person in a team that masks personal data gets the draft
        with its anchor texts and compared values hidden (valuesHidden)."""
        mask = await extractor.sees_masked(who)
        drafted = found(await document_types.suggest_template(who, type_id, body.extraction_ids), "Document type")
        if mask:
            drafted = {**seen("TemplateSuggestion", drafted, NO_FIELDS), "valuesHidden": True}
        return ok(drafted)

    @types.get(
        "/{type_id}/template-offers",
        response_model=Envelope[list[TemplateOffer]],
        dependencies=[service_scope("view")],
    )
    async def template_offers(type_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Groups of at least 5 checked model reads of one layout that no current template reads."""
        return ok(found(await document_types.template_offers(who, type_id), "Document type"))

    @types.get(
        "/{type_id}/examples",
        response_model=DocumentTypeExamples,
        dependencies=[service_scope("view")],
    )
    async def list_examples(type_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The corrections people made on the type's reads, which its later reads are given, newest first. One made on
        a read of a file the caller may not read is left out and counted in hiddenExamples, beside `data`, which stays
        the list."""
        rows, hidden = found(await document_types.list_examples(who, type_id), "Document type")
        return ok(rows, beside={"hiddenExamples": hidden})

    @types.delete(
        "/{type_id}/examples/{example_id}",
        status_code=204,
        response_class=Response,
        dependencies=[service_scope("edit")],
    )
    async def remove_example(type_id: str, example_id: str, who: Caller, _: Tx) -> Response:  # pyright: ignore[reportUnusedFunction]
        """Later reads of the type are no longer given this example."""
        if not await document_types.remove_example(who, type_id, example_id):
            raise NotFound("Example")
        return Response(status_code=204)

    @types.post(
        "/{type_id}/samples", status_code=201, response_model=Envelope[Sample], dependencies=[service_scope("edit")]
    )
    async def add_sample(type_id: str, body: SampleIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A team file and the values it should read; Files keeps the file while the sample names it. A person in a
        team that masks personal data reads the values back masked. 400 for an expected value that holds a mask
        placeholder from such a person, or that is a placeholder alone from any person."""
        mask = await extractor.sees_masked(who)
        made = found(
            await document_types.add_sample(who, type_id, body.model_dump(mode="json", by_alias=True), masked=mask),
            "Document type",
        )
        return ok(made, 201)

    @types.delete(
        "/{type_id}/samples/{sample_id}", status_code=204, response_class=Response, dependencies=[service_scope("edit")]
    )
    async def remove_sample(type_id: str, sample_id: str, who: Caller) -> Response:  # pyright: ignore[reportUnusedFunction]
        if not await document_types.remove_sample(who, type_id, sample_id):
            raise NotFound("Sample")
        return Response(status_code=204)

    @types.get(
        "/{type_id}/versions/{version}/test-estimate",
        response_model=Envelope[TestEstimate],
        dependencies=[service_scope("view")],
    )
    async def test_estimate(type_id: str, version: int, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """What testing the version spends: calls and cost, before it runs."""
        return ok(found(await document_types.estimate(who, type_id, version), "Document type version"))

    @types.post(
        "/{type_id}/versions/{version}/test-runs",
        status_code=202,
        response_model=Envelope[TestRun],
        dependencies=[service_scope("edit")],
    )
    async def run_test(type_id: str, version: int, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Runs every sample (at most 20) through extraction with this version; poll the test for its results."""
        mask = await extractor.sees_masked(who)
        run = found(await document_types.start_test(who, type_id, version), "Document type version")
        return ok(seen("TestRun", run, NO_FIELDS) if mask else run, 202)

    @types.get("/{type_id}/test-runs/{test_id}", response_model=Envelope[TestRun], dependencies=[service_scope("view")])
    async def get_test(type_id: str, test_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The run and its results; a sample's result from a file the caller may not read is left out and counted in
        hiddenSamples. A person in a team that masks personal data reads the expected and read values masked."""
        mask = await extractor.sees_masked(who)
        return ok(found(await document_types.get_test(who, type_id, test_id, masked=mask), "Test run"))

    @types.get("/{type_id}/try-estimate", response_model=Envelope[TryEstimate], dependencies=[service_scope("view")])
    async def try_estimate(  # pyright: ignore[reportUnusedFunction]
        type_id: str,
        who: Caller,
        files: int = Query(ge=1, le=MAX_TRY_FILES),
        reading_tier: Literal["fast", "accurate"] | None = Query(None, alias="readingTier"),
        many: bool = False,
    ) -> JSONResponse:
        """What a try of the type on that many files spends, before it runs: the `estimate` its start answers with
        for a version with the same `many` and `readingTier` (the team's when left out).
        Refused where the start would refuse the caller: 403 without the right to change the type, 400 when the team
        hides personal data from them."""
        told = await tries.estimate(who, type_id, files, many=many, tier=reading_tier)
        return ok(found(told, "Document type"))

    @types.get("/{type_id}/read-files", response_model=Envelope[ReadFiles], dependencies=[service_scope("view")])
    async def read_files(  # pyright: ignore[reportUnusedFunction]
        type_id: str, who: Caller, limit: int = Query(10, ge=1, le=MAX_READ_FILES)
    ) -> JSONResponse:
        """The files this type has read, the one read last first, to pick from for a try: each has a stored read to
        compare with. A file read only in part is left out, and so is one the caller may not read."""
        return ok(found(await tries.read_files(who, type_id, limit), "Document type"))

    @types.post(
        "/{type_id}/tries",
        status_code=202,
        response_model=Envelope[DocumentTypeTry],
        dependencies=[service_scope("run", also="edit")],
    )
    async def start_try(type_id: str, body: DocumentTypeTryIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Reads up to 5 files with a version that is not saved, and changes nothing else: no version, no read of the
        files, no value on them. Poll the try for its values. It needs the right to change the type and the right to
        read files, and spends what reading the files spends (`estimate`). One try of a type runs at a time (409). 400
        for a person whose team hides personal data from them."""
        asked = body.version.asked()
        return ok(found(await tries.start(who, type_id, asked, body.file_ids), "Document type"), 202)

    @types.get(
        "/{type_id}/tries/{try_id}", response_model=Envelope[DocumentTypeTry], dependencies=[service_scope("view")]
    )
    async def get_try(type_id: str, try_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The try, and for each file each field's value as tried beside the one the file's newest read of the type
        holds. A file the caller may not read, or one deleted since, is left out and counted in hiddenFiles. A person
        in a team that masks personal data reads how each file went and no value (valuesHidden). Kept 30 days."""
        mask = await extractor.sees_masked(who)
        return ok(found(await tries.get(who, type_id, try_id, masked=mask), "Try"))

    app.include_router(docs)
    app.include_router(types)
    app.include_router(exports_router(exports), responses=errors)
    app.include_router(jobs_router(readings, config, who=who, scope=service_scope))
    app.state.plugin_templates = plugin_templates
    app.include_router(
        templates_router(
            copies=copies,
            document_types=document_types,
            caller=who,
            scope=service_scope,
            responses=errors,
        )
    )
    return app


def _page_of(layout: shapes.Layout, page: int) -> shapes.Layout:
    """One page of a layout: its page entry, blocks and words."""
    return {
        "engine": layout["engine"],
        "pages": [p for p in layout["pages"] if p["number"] == page],
        "blocks": [b for b in layout["blocks"] if b["page"] == page],
        "words": [w for w in layout["words"] if w["page"] == page],
    }


def build_stores(engine: Any) -> tuple[ExtractionsStore, DocumentTypesStore]:
    return ExtractionsStore(engine), DocumentTypesStore(engine)
