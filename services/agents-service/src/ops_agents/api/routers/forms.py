"""Hosted forms: a workflow's start form shared as a page of its own.

A builder shares a live workflow whose Request trigger declares its inputs, as a signed link that expires or as a
members-only page. The link's token is `fk.<tenant>.<team>.<form>.<secret>`: a submission enters the tenant and team
it names and reads the form by id there, so no read crosses teams, then checks the URL's slug against the form and
the secret against its hash. Before sign-in the page shows the form's title, description and fields only.

Submissions are limited twice: 10 a minute per client address, the address read through the deploy's trusted proxies
only (ops_service_kit.client_address; the service runs uvicorn without proxy headers, so the peer is the
connection's own), and the form's daily cap, counted with the form's row locked (`FormLinks.reserve`).

The builder routes (share, list, rotate, change) answer in one request transaction (`Tx`). The public and members reads
open one themselves once the link or team is entered. The rest take none: a submission records its `rate_limited` or
`daily_cap` activity row before answering 429, and one transaction would roll that row back with the refusal; a file
upload calls files-service with no connection held; and the members-only page enters each of the person's teams in
turn, each with a transaction of its own, until a test shows one request connection re-scoped to each team.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, NotRequired, TypeAlias, TypedDict, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from ops_engine import default_registry
from ops_engine.node_types import start_form
from ops_engine.store import DefinitionRow, DefinitionStore, RunStore
from ops_files_client import FilesClient, FilesRefused
from ops_identity.fastapi import Tx
from ops_service_kit import narrow
from ops_service_kit.client_address import client_address
from ops_service_kit.errors import (
    Conflict,
    Forbidden,
    NotFound,
    ServiceUnavailable,
    TooManyRequests,
    Unauthorized,
    Unprocessable,
)
from ops_service_kit.http import Envelope, In, Json, JsonValue, ListResult, Out
from ops_service_kit.listing import ListQuery
from ops_service_kit.logging import get_logger
from ops_service_kit.names import Name, slugify
from ops_store import isolation

from ...store.engine import EngineTransactions
from ...store.form_links import FormLinkRow, FormLinks, source_of
from ...store.tenancy import current_tenant
from ...store.trigger_events import TriggerEvent, TriggerEvents
from ..auth import Principal, principal, reader_of, require_builder, started_by
from ..deps import Runtime, runtime
from ..engine_runs import live_version, start_run
from ..envelope import ok
from ..run_starts import filled
from ..widget_sessions import RateLimit

log = get_logger("ops_agents.api.routers.forms")
router = APIRouter()
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040
# A workflow's forms are read with the workflows view cell, as every GET under /v1/workflows is.
Reader: TypeAlias = Annotated[Principal, Depends(reader_of("workflows"))]  # noqa: UP040

# The isolation context of a link submission: the tenant and team its signed token names.
FORM = "form"
TOKEN = re.compile(r"^fk\.(?P<tenant>.+)\.(?P<team>[^.]+)\.(?P<form>[^.]+)\.(?P<secret>[A-Za-z0-9_-]+)$")
PER_MINUTE = 10
DEFAULT_DAYS = 30
DEFAULT_CAP = 200
# How a link run is created: read by actors as a trigger named by the form's title.
FORM_TRIGGER = "trigger:form:"
HOSTED_FORM = "start:hosted_form"
EXPIRED = "This link has expired or was replaced. Ask whoever sent it to you for a new one."
limits = RateLimit()


class FormIn(In):
    mode: Literal["link", "members"] = "link"
    expires_in_days: int = Field(default=DEFAULT_DAYS, ge=1, le=90)
    daily_cap: int = Field(default=DEFAULT_CAP, ge=1, le=10_000)
    title: Name | None = None
    description: str = Field(default="", max_length=1000)
    after_text: str = Field(default="", max_length=1000)


class FormPatch(In):
    paused: bool | None = None
    daily_cap: int | None = Field(default=None, ge=1, le=10_000)
    after_text: str | None = Field(default=None, max_length=1000)


class SubmitIn(In):
    values: dict[str, Any] = Field(default_factory=dict[str, Any])


class FormView(Out):
    id: str
    workflow_id: str
    slug: str
    mode: Literal["link", "members"]
    title: str
    description: str
    after_text: str
    expires_at: str
    daily_cap: int
    paused: bool
    # The page's path; with the link's token only when it was just made (create or Rotate).
    url: str
    token: str | None = None
    # Whether the caller may rotate, pause or change the form: the check those routes run.
    can_edit: bool


class FormFields(Out):
    schema_: dict[str, JsonValue] = Field(alias="schema")
    takes_files: bool | None = None
    # On a public form that takes files: whether files-service has them scanned. Left out when it did not answer.
    files_scanned: bool | None = None


class PublicForm(Out):
    """All a person sees before sign-in: no team, no workflow id."""

    title: str
    description: str
    form: FormFields
    after_text: str


class Received(Out):
    received: bool
    # The run a members-only submission started; a link submission never sees its run.
    run_id: str | None = None


class UploadedFile(Out):
    file_id: str
    name: str


class FormViewJSON(TypedDict):
    """`FormView` as `_view` builds it, in reply order; `token` only when the link was just made."""

    id: str
    workflowId: str
    slug: str
    mode: str
    title: str
    description: str
    afterText: str
    expiresAt: str
    dailyCap: int
    paused: bool
    url: str
    canEdit: bool
    token: NotRequired[str]


class FormFieldsJSON(TypedDict, total=False):
    """`FormFields`: the start form's keys a person may see, those it has."""

    schema: JsonValue
    takesFiles: JsonValue
    filesScanned: bool


class PublicFormJSON(TypedDict):
    """`PublicForm` as `_public` builds it, in reply order."""

    title: str
    description: str
    form: FormFieldsJSON
    afterText: str


class ReceivedJSON(TypedDict):
    """`Received`; `runId` on a members-only submission."""

    received: bool
    runId: NotRequired[str]


def _links(rt: Runtime) -> FormLinks:
    return FormLinks(rt.db)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _token(tenant: str, team: str, form_id: str) -> tuple[str, str]:
    secret = secrets.token_urlsafe(24)
    return f"fk.{tenant}.{team}.{form_id}.{secret}", _hash(secret)


def _slug(title: str) -> str:
    words = slugify(title, width=60, fallback="form")
    return f"{words}-{secrets.token_hex(3)}"


def _may_edit(me: Principal, team_id: str, form_id: str) -> bool:
    """`_own`'s check (`can(workflows, edit)` in the form's team) as a flag, so the page and the routes agree."""
    try:
        require_builder(me, area="workflows", team_id=team_id, action="edit", what=f"form {form_id}")
    except Forbidden:
        return False
    return True


def _view(row: FormLinkRow, me: Principal, token: str | None = None) -> FormViewJSON:
    out: FormViewJSON = {
        "id": row.id,
        "workflowId": row.workflow_id,
        "slug": row.slug,
        "mode": row.mode,
        "title": row.title,
        "description": row.description,
        "afterText": row.after_text,
        "expiresAt": row.expires_at,
        "dailyCap": row.daily_cap,
        "paused": row.paused,
        "url": f"/f/{row.slug}" + (f"?t={token}" if token else ""),
        "canEdit": _may_edit(me, row.team_id, row.id),
    }
    if token:
        out["token"] = token
    return out


def _inputs(stored: DefinitionRow) -> Json:
    """The live version's start form, when its trigger declares inputs a person can fill. A schema that is not an
    object raises, as it did."""
    form = start_form(stored.definition, default_registry())
    if (
        form is None
        or form.get("kind") != "form"
        or not narrow.an_object(form["schema"], "start form schema").get("properties")
    ):
        raise Conflict(
            "This workflow's Request trigger has no input form. Add the fields people fill in to the trigger first.",
            code="form_needs_inputs",
        )
    return form


def _store(rt: Runtime) -> DefinitionStore:
    return DefinitionStore(EngineTransactions(rt.db))


@router.post(
    "/v1/workflows/{workflow_id}/forms",
    name="create",
    tags=["workflows.forms"],
    status_code=201,
    response_model=Envelope[FormView],
)
async def create_form(rt: Rt, me: Me, _: Tx, workflow_id: str, body: FormIn) -> JSONResponse:
    """Shares the workflow's live start form as a page: a signed link that expires, or a members-only page. The token
    is shown once, here and on Rotate."""
    stored = await live_version(_store(rt), workflow_id, None, team=me.team_id)
    team = stored.team_id or me.team_id
    require_builder(me, area="workflows", team_id=team, action="edit", what=f"workflow {workflow_id}")
    _inputs(stored)
    title = body.title or stored.name or workflow_id
    expires = (datetime.now(UTC) + timedelta(days=body.expires_in_days)).isoformat()
    links = _links(rt)
    row = await links.create(
        team_id=me.team_id,
        workflow_id=workflow_id,
        slug=_slug(title),
        mode=body.mode,
        daily_cap=body.daily_cap,
        expires_at=expires,
        created_by=started_by(me),
        title=title,
        description=body.description,
        after_text=body.after_text,
    )
    token, hashed = _token(current_tenant(), me.team_id, row.id)
    row = await links.update(row.id, token_hash=hashed) or row
    return ok(_view(row, me, token if body.mode == "link" else None), 201)


@router.get(
    "/v1/workflows/{workflow_id}/forms",
    name="get",
    tags=["workflows.forms"],
    response_model=Envelope[ListResult[FormView]],
)
async def workflow_forms(rt: Rt, me: Reader, _: Tx, workflow_id: str, q: ListQuery) -> JSONResponse:
    """The workflow's forms in the caller's team on the shared list contract: newest first, then by id; `search`
    matches the title and slug, `ids` names forms."""
    listed = await _links(rt).page(workflow_id, q)
    return ok({**listed, "data": [_view(FormLinkRow.model_validate(r), me) for r in listed["data"]]})


async def _own(rt: Runtime, me: Principal, form_id: str) -> FormLinkRow:
    row = await _links(rt).get(form_id)
    if row is None:
        raise NotFound(f"Form {form_id}")
    require_builder(me, area="workflows", team_id=row.team_id, action="edit", what=f"form {form_id}")
    return row


@router.post("/v1/forms/{form_id}/rotate", name="rotate", tags=["workflows.forms"], response_model=Envelope[FormView])
async def rotate_form(rt: Rt, me: Me, _: Tx, form_id: str) -> JSONResponse:
    """A new link for the form; the old one stops working at once."""
    row = await _own(rt, me, form_id)
    token, hashed = _token(current_tenant(), row.team_id, form_id)
    now = datetime.now(UTC).isoformat()
    row = await _links(rt).update(form_id, token_hash=hashed, rotated_at=now) or row
    return ok(_view(row, me, token))


@router.patch("/v1/forms/{form_id}", name="update", tags=["workflows.forms"], response_model=Envelope[FormView])
async def update_form(rt: Rt, me: Me, _: Tx, form_id: str, body: FormPatch) -> JSONResponse:
    await _own(rt, me, form_id)
    changes = body.model_dump(exclude_none=True)
    row = await _links(rt).update(form_id, **changes) if changes else await _links(rt).get(form_id)
    assert row is not None
    return ok(_view(row, me))


def _opened(token: str, slug: str) -> tuple[str, str, str, str]:
    """The tenant, team, form and secret a link's token names; 401 when it is not one of ours."""
    m = TOKEN.match(token or "")
    if m is None:
        raise Unauthorized(EXPIRED, code="form_link_expired")
    return m["tenant"], m["team"], m["form"], m["secret"]


async def _linked(rt: Runtime, slug: str, token: str) -> FormLinkRow:
    """The form a link opens, inside the tenant and team its token names: 404 for a token made for another form, 401
    for an expired, rotated or paused one."""
    tenant, team, form_id, secret = _opened(token, slug)
    isolation.enter(tenant, team, kind=FORM)
    return await _link_row(rt, slug, form_id, secret)


async def _link_row(rt: Runtime, slug: str, form_id: str, secret: str) -> FormLinkRow:
    row = await _links(rt).get(form_id)
    if row is None or row.slug != slug:
        raise NotFound("Form")
    fresh = hmac.compare_digest(_hash(secret), row.token_hash)
    if not fresh or row.mode != "link" or row.paused or row.expires_at <= datetime.now(UTC).isoformat():
        raise Unauthorized(EXPIRED, code="form_link_expired")
    return row


def _public(row: FormLinkRow, form: Json) -> PublicFormJSON:
    """What a person sees before sign-in: the form's title, description and fields, and what is said after."""
    shown: FormFieldsJSON = {}
    if "schema" in form:
        shown["schema"] = form["schema"]
    if "takesFiles" in form:
        shown["takesFiles"] = form["takesFiles"]
    return {"title": row.title, "description": row.description, "form": shown, "afterText": row.after_text}


@router.get("/v1/forms/public/{slug}", name="public", tags=["workflows.forms"], response_model=Envelope[PublicForm])
async def public_form(rt: Rt, slug: str, t: Annotated[str, Query()] = "") -> JSONResponse:
    tenant, team, form_id, secret = _opened(t, slug)
    isolation.enter(tenant, team, kind=FORM)
    async with isolation.request_transaction():  # the link and the live version are one read
        row = await _link_row(rt, slug, form_id, secret)
        stored = await live_version(_store(rt), row.workflow_id, None, team=row.team_id)
    shown = _public(row, _inputs(stored))
    scanned = await _files_scanned(rt, row.team_id) if shown["form"].get("takesFiles") else None
    if scanned is not None:
        shown["form"]["filesScanned"] = scanned
    return ok(shown)


async def _files_scanned(rt: Runtime, team: str) -> bool | None:
    """Whether files-service has a form's files scanned; None when it cannot say, so the form still opens."""
    files = cast(FilesClient | None, rt.start_files)
    if files is None:
        return None
    try:
        return await files.scanning(current_tenant(), team)
    except (FilesRefused, ServiceUnavailable) as e:
        log.warning("form_scan_mode_unknown", error=type(e).__name__)
        return None


async def _record(rt: Runtime, row: FormLinkRow, outcome: str, sender: str, detail: Json) -> None:
    await TriggerEvents(rt.db).add(
        TriggerEvent(
            team_id=row.team_id,
            workflow_id=row.workflow_id,
            source=source_of(row.id),
            event_key=f"form:{row.id}:{secrets.token_hex(8)}",
            sender=sender,
            subject=row.title,
            received_at=datetime.now(UTC).isoformat(),
            outcome=outcome,  # pyright: ignore[reportArgumentType]
            detail=detail,
        )
    )


async def _submit(
    rt: Runtime, row: FormLinkRow, values: Json, *, sender: str, created_by: str, via: str | None
) -> ReceivedJSON:
    """Starts the form's run on the live version in the form's team, once its place under the daily cap is taken."""
    stored = await live_version(_store(rt), row.workflow_id, None, team=row.team_id)
    values = filled(_inputs(stored), values)
    links = _links(rt)
    reserved = await links.reserve(
        row.id,
        cap=row.daily_cap,
        since=datetime.now(UTC).date().isoformat(),
        event=TriggerEvent(
            team_id=row.team_id,
            workflow_id=row.workflow_id,
            source=source_of(row.id),
            event_key=f"form:{row.id}:{secrets.token_hex(8)}",
            sender=sender,
            subject=row.title,
            received_at=datetime.now(UTC).isoformat(),
            outcome="started",
        ),
    )
    if reserved is None:
        await _record(rt, row, "daily_cap", sender, {"dailyCap": row.daily_cap})
        raise TooManyRequests(
            "This form has taken as many requests as it can today. Please try again tomorrow.", code="daily_cap"
        )
    try:
        run, _ = await start_run(
            RunStore(EngineTransactions(rt.db)),
            stored,
            team_id=row.team_id,
            mode="live",
            input=values,
            run_key=f"form:{row.id}:{reserved}",
            created_by=created_by,
            started_via=via,
        )
    except Exception as e:
        await links.settle(reserved, run_id=None, failed=f"{type(e).__name__}: {str(e)[:300]}")
        raise
    await links.settle(reserved, run_id=run.id)
    return {"received": True, "runId": run.id}


@router.post(
    "/v1/forms/public/{slug}/submit",
    name="submit_public",
    tags=["workflows.forms"],
    status_code=202,
    response_model=Envelope[Received],
)
async def submit_public(
    rt: Rt, request: Request, slug: str, body: SubmitIn, t: Annotated[str, Query()] = ""
) -> JSONResponse:
    row = await _linked(rt, slug, t)
    address = client_address(request, rt.settings.forms_trusted_proxies)
    if limits.hit(f"form:{row.id}:{address}", PER_MINUTE) is not None:
        await _record(
            rt, row, "rate_limited", address, {"message": "More than 10 submissions in a minute from one address."}
        )
        raise TooManyRequests(
            "Too many submissions from this address. Try again in a minute.", code="form_rate_limited"
        )
    await _submit(rt, row, body.values, sender=address, created_by=FORM_TRIGGER + row.id, via=None)
    return ok({"received": True}, 202)


@router.post(
    "/v1/forms/public/{slug}/files",
    name="upload_public",
    tags=["workflows.forms"],
    status_code=201,
    response_model=Envelope[UploadedFile],
)
async def upload_public(
    rt: Rt, request: Request, slug: str, t: Annotated[str, Query()] = "", name: str = "file"
) -> JSONResponse:
    """A file for one of the form's file fields, stored in Files in the form's team and scanned like any upload; the
    answer's `fileId` goes in that field's value."""
    row = await _linked(rt, slug, t)
    files = cast(FilesClient | None, rt.start_files)
    if files is None:
        raise ServiceUnavailable("A form's files are stored in Files, and this service has no Files URL.")
    data = await request.body()
    try:
        stored = await files.write(
            current_tenant(),
            row.team_id,
            data,
            name=name[:200],
            mime=request.headers.get("content-type") or "application/octet-stream",
            purpose="case_attachment",
            uploaded_by=FORM_TRIGGER + row.id,
        )
    except FilesRefused as e:
        raise Unprocessable(str(e), code="file_refused") from e
    return ok({"fileId": stored.file.id, "name": stored.file.name}, 201)


async def _member_form(rt: Runtime, me: Principal, slug: str) -> FormLinkRow:
    """The members-only form at `slug` in one of the person's own teams; anyone else is refused, the same way whether
    the form is another team's or does not exist."""
    return (await _member_form_in(rt, me, slug, with_version=False))[0]


async def _member_form_in(
    rt: Runtime, me: Principal, slug: str, *, with_version: bool
) -> tuple[FormLinkRow, DefinitionRow | None]:
    """The form and, when asked, its live version: read in one transaction in the team that has the form. Each team is
    entered before its transaction opens, so a team that has none ends its own."""
    for team in dict.fromkeys((me.team_id, *me.team_ids)):
        isolation.enter(current_tenant(), team, kind=FORM)
        async with isolation.request_transaction():
            row = await _links(rt).by_slug(slug)
            if row is not None and row.mode == "members" and not row.paused:
                stored = (
                    await live_version(_store(rt), row.workflow_id, None, team=row.team_id) if with_version else None
                )
                return row, stored
    raise Forbidden("Only members of the team that shares this form can send it.", code="form_members_only")


@router.get("/v1/forms/{slug}/members", name="member", tags=["workflows.forms"], response_model=Envelope[PublicForm])
async def member_form(rt: Rt, me: Me, slug: str) -> JSONResponse:
    row, stored = await _member_form_in(rt, me, slug, with_version=True)
    return ok(_public(row, _inputs(cast(DefinitionRow, stored))))


@router.post(
    "/v1/forms/{slug}/members",
    name="submit_member",
    tags=["workflows.forms"],
    status_code=202,
    response_model=Envelope[Received],
)
async def submit_member(rt: Rt, me: Me, slug: str, body: SubmitIn) -> JSONResponse:
    row = await _member_form(rt, me, slug)
    started = await _submit(rt, row, body.values, sender=me.email, created_by=started_by(me), via=HOSTED_FORM)
    return ok(started, 202)
