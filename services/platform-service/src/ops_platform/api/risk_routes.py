"""The Risk area's routes: GET /v1/risk/portfolio, /v1/risk/projects/{id}, /v1/risk/projects/{id}/hub,
/v1/risk/assessments/{id}/draft, /v1/risk/subject-options, /v1/risk/owner-options, /v1/risk/business-lines and
/v1/risk/corpus, POST /v1/risk/projects, /v1/risk/projects/{id}/answers, /v1/risk/answers, /v1/risk/business-lines and
/v1/risk/corpus, and PATCH /v1/risk/projects/{id}.

Each acts in one team, chosen as every team route chooses it (`acting`: X-Team-Id among the caller's teams, else 403),
and reads through the source on `app.state.risk_source` (ops_platform.risk). The routes are always registered, so the
committed OpenAPI document does not depend on the install's flags; with risk_area off each answers 404, as a route that
does not exist would. Every route needs Manage in AI Risk (`risk.manage`) in the acting team, the area's one action,
for reads and writes alike (403 `admin_required` otherwise). Only a person uses the area: an
API key in either header is refused 401 `person_sign_in_required` before any credential is read.

The create, the hub, the corpus and the Ask call kb-service and agents-service as the person
(`ops_platform.as_person`), so they take no request transaction: no other service is called while a platform
transaction is open. Creating the corpus also needs `team.manage` in the acting team, checked after the sample check.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, Path, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import JsonValue, StringConstraints

from ops_identity.client import ServiceUnreachable
from ops_identity.fastapi import Tx
from ops_identity.resolve import is_api_key
from ops_service_kit.errors import (
    Conflict,
    Forbidden,
    NotFound,
    ServiceUnavailable,
    Unauthorized,
    Unprocessable,
    ValidationFailed,
)
from ops_service_kit.http import Envelope, ListResult, OptionsPage, error_responses, ok, options_page, options_window
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.listing import ListQuery
from ops_service_kit.settings import Settings
from ops_store import isolation

from ..as_person import Person, PersonCalls
from ..audit_log import AuditReader
from ..risk import (
    DEFAULT_WEEKS,
    MAX_WEEKS,
    MIN_WEEKS,
    DraftRisk,
    ProjectKind,
    RiskAssessmentDraft,
    RiskPortfolio,
    RiskProjectHub,
    RiskSource,
    RiskSubject,
    risk_source,
)
from ..risk_ask import Asking, RiskAnswer, RiskAskIn
from ..risk_corpus import KNOWLEDGE_UNREACHABLE, RiskCorpus, RiskCorpusIn, TeamCorpus
from ..risk_documents import RequiredDocuments
from ..risk_drafts import DraftAcceptIn, DraftAskIn, DraftMakeIn, DraftRewriteIn, Drafts
from ..risk_intake import (
    AssessmentForm,
    AssessmentIn,
    EvidenceCounts,
    Intake,
    LevelFilter,
    PastAssessment,
    RiskAssessment,
    RiskEvidence,
    RiskLevelIn,
    RiskLevelOut,
    assessment_form,
)
from ..risk_lines import BusinessLineIn, BusinessLines, BusinessLinesOut
from ..risk_projects import (
    InventoryEntry,
    InventorySource,
    ProjectCreate,
    ProjectDelete,
    ProjectEdit,
    RiskProject,
    RiskProjectEditIn,
    RiskProjectIn,
    entry_out,
)
from ..risk_register import (
    Band,
    Origin,
    Register,
    RiskCloseIn,
    RiskEntry,
    RiskEntryIn,
    RiskEntryPatch,
    TeamRiskEntry,
    sample_refusal,
)
from ..risk_reviews import (
    Checker,
    DecisionIn,
    DecisionOut,
    Decisions,
    ReviewId,
    RiskActivityEntry,
    SignOffIn,
    SignOffs,
)
from ..risk_subjects import SubjectOptions, SubjectPicker
from ..store.members import Actor
from ..store.policies import PolicyStore
from ..store.risk_assessments import RiskAssessments
from ..store.risk_drafts import RiskDrafts
from ..store.risk_entries import RiskEntries
from ..store.risk_projects import RiskProjects
from ..teams import Members

RecordId = Annotated[str, Path(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")]
Source = Annotated[RiskSource, Depends(risk_source)]


ERRORS = error_responses()

# The most documents one evidence file lists; past it the download is refused rather than cut short.
EVIDENCE_DOCUMENTS = 5_000
# Why an evidence file has no documents list, by what Knowledge answered.
EVIDENCE_NOTICES = {
    "refused": "Knowledge did not let you list this project's documents, so the file has none. Ask a team admin "
    "for knowledge view.",
    "deleted": "This project's knowledge base was deleted in Knowledge, so the file has no documents.",
}


def person_only(
    authorization: Annotated[str | None, Header()] = None, x_api_key: Annotated[str | None, Header()] = None
) -> None:
    """AI Risk is used by a person, signed in to the console; a script's API key is told so."""
    if is_api_key(authorization, x_api_key):
        raise Unauthorized(
            "AI Risk changes need a person's sign-in. Sign in to the console and try again.",
            code="person_sign_in_required",
        )


def install_risk_routes(
    app: FastAPI,
    acting: Callable[..., Awaitable[Actor]],
    settings: Settings,
    people: Members,
    *,
    projects: RiskProjects,
    entries: RiskEntries,
    policy_store: PolicyStore,
    audit: AuditReader,
) -> None:
    # Signed in first, so a caller with no credentials gets 401 as on every other route, never a 404 that
    # tells them whether the area is on. Tx comes first so `acting` reads inside the request's one transaction;
    # FastAPI caches both, so the route gets the same transaction and actor. The flag is checked before the cell, so
    # an install with the area off answers 404 to everyone and a refusal never says the area exists. The cell is read
    # from the roles the database holds now (`require_admin`), so a demoted admin loses the area at once.
    def flag_on() -> None:
        if not settings.feature_flags.on("risk_area"):
            raise NotFound("Not found.")

    async def require_risk(actor: Actor) -> None:
        flag_on()
        await people.require_admin(actor, "risk", "manage")

    # Signed in first (401 before 404), then the flag; no transaction of its own, as `acting` is cached.
    async def area_flag(_: Annotated[Actor, Depends(acting)]) -> None:
        flag_on()

    async def area_on(_tx: Tx, actor: Annotated[Actor, Depends(acting)]) -> None:
        await require_risk(actor)

    # The routes that call another service take no request transaction: the create runs the gate in its own, and the
    # hub runs it in the one short transaction its project read shares, ended before agents-service is asked.
    async def area_on_no_tx(actor: Annotated[Actor, Depends(acting)]) -> None:
        await require_risk(actor)

    def calls() -> PersonCalls:
        """Built on first use, so an install on sample data needs no kb or agents endpoint."""
        if getattr(app.state, "risk_calls", None) is None:
            app.state.risk_calls = PersonCalls.build(settings)
        return app.state.risk_calls

    def person_of(request: Request, actor: Actor) -> Person:
        return Person(request.headers.get("authorization", ""), actor.tenant_id, actor.team_id)

    stored = settings.risk_source == "stored"
    lines = BusinessLines(policy_store, people)
    creating = ProjectCreate(projects, policy_store, lines, people, stored=stored)
    editing = ProjectEdit(creating)
    deleting = ProjectDelete(projects, people, stored=stored)
    corpus = TeamCorpus(policy_store, people, stored=stored)
    asking = Asking(projects, corpus, settings.risk_asks_per_hour)
    picker = SubjectPicker(projects, stored=stored)
    intake = Intake(RiskAssessments(projects), people, stored=stored)
    register = Register(entries, projects, people, stored=stored)
    sign_offs = SignOffs(RiskAssessments(projects), projects, stored=stored)
    drafting = Drafts(RiskDrafts(projects), entries, asking, stored=stored)
    key = Depends(person_only)

    @app.get(
        "/v1/risk/portfolio",
        name="portfolio",
        tags=["risk"],
        response_model=Envelope[RiskPortfolio],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def portfolio(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        actor: Annotated[Actor, Depends(acting)],
        source: Source,
        weeks: Annotated[int, Query(ge=MIN_WEEKS, le=MAX_WEEKS)] = DEFAULT_WEEKS,
    ) -> Any:
        """Every project the team's second line reviews: the headline numbers, the weekly trend over `weeks` weeks
        ending this week, risk by business line and by category, what needs a decision, and the projects, highest
        residual risk first."""
        held = await source.portfolio(actor.tenant_id, actor.team_id, weeks)
        return ok(held.model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/projects",
        name="create_project",
        tags=["risk"],
        status_code=201,
        response_model=Envelope[RiskProject],
        responses={
            **ERRORS,
            200: {"model": Envelope[RiskProject], "description": "The same create again: the project it saved."},
        },
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def create_project(  # pyright: ignore[reportUnusedFunction]
        request: Request, body: RiskProjectIn, actor: Annotated[Actor, Depends(acting)]
    ) -> JSONResponse:
        """Saves a risk project in the acting team and makes its knowledge base, "Risk: {name}", in Knowledge as the
        caller (who needs knowledge.create there too). Send `id` (rp_...) to make a repeat safe: the same body again
        answers 200 with the saved project, or saves it on the base an interrupted create left. `ownerUserId` names who
        answers for it (the caller when left out); 400 `validation_failed` on field `ownerUserId` when that person is
        not an active member of the acting team. 409 `sample_source` on
        an install that shows sample data; 409 `name_taken` for a name (any case) and `subject_taken` (with the
        holding `projectId`) for an agent or workflow already a project here; 409 `already_created` (with its
        `projectId`) when this `id` was saved with other values; 409 `id_retired` when the `id` belonged to a base
        that was deleted, which Knowledge never issues again, and `id_taken` when another team holds it (nothing is
        made; send a new `id`); 503 `knowledge_unavailable` when Knowledge did not answer, with nothing left
        behind."""
        status, made = await creating.create(actor, person_of(request, actor), calls, body)
        return ok(made.model_dump(by_alias=True, mode="json"), status)

    @app.delete(
        "/v1/risk/projects/{project_id}",
        name="delete_project",
        tags=["risk"],
        status_code=204,
        responses=ERRORS,
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def delete_project(  # pyright: ignore[reportUnusedFunction]
        request: Request,
        actor: Annotated[Actor, Depends(acting)],
        project_id: Annotated[str, Path(pattern=r"^rp_[a-z0-9_]{1,40}$")],
    ) -> Response:
        """Deletes the project and its knowledge base in Knowledge, as the caller, with an audit entry. A team admin
        (`team.manage`) only, 403 `admin_required` otherwise; 404 for a project the team does not hold; 409
        `sample_source` on an install that shows sample data; 503 `knowledge_unavailable` when Knowledge did not
        answer, with the project kept so the same delete can be sent again."""
        await deleting.delete(actor, person_of(request, actor), calls, project_id)
        return Response(status_code=204)

    @app.get(
        "/v1/risk/projects/{project_id}/risks",
        name="register",
        tags=["risk"],
        response_model=Envelope[ListResult[RiskEntry]],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def list_risks(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        actor: Annotated[Actor, Depends(acting)],
        project_id: RecordId,
    ) -> Any:
        """One page of the project's register on the shared list contract, newest first, searched by title, open and
        closed; `sortBy=status&sortOrder=desc` lists open risks first, newest first in each. Each risk comes with its
        scores and band worked out here: the residual score when both residual ratings are
        given, else the inherent one. 404 for a project the team does not hold."""
        page = await register.page(actor, project_id, q)
        return ok({**page, "data": [e.model_dump(by_alias=True, mode="json") for e in page["data"]]})

    @app.get(
        "/v1/risk/register",
        name="team_register",
        tags=["risk"],
        response_model=Envelope[ListResult[TeamRiskEntry]],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def team_register(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        actor: Annotated[Actor, Depends(acting)],
        *,
        project_id: Annotated[list[str] | None, Query(alias="projectId")] = None,
        category: Annotated[list[str] | None, Query()] = None,
        origin: Annotated[list[Origin] | None, Query()] = None,
        status: Annotated[list[Literal["open", "closed"]] | None, Query()] = None,
        band: Annotated[list[Band] | None, Query()] = None,
        owner: Annotated[list[str] | None, Query()] = None,
        cell: Annotated[list[Annotated[str, StringConstraints(pattern=r"^[1-5]x[1-5]$")]] | None, Query()] = None,
    ) -> Any:
        """Every risk of the team's projects on the shared list contract, newest first, each with its project's name;
        search matches the risk's title or the project's name. Filters and facets, each given once per value with any
        value matching: `projectId`, `category`, `origin`, `status`, `band`, `owner` (a user id) and `cell`
        (`<likelihood>x<impact>`, the residual rating when both are given, else the inherent one). The facets give the
        preset counts and the 5 by 5 heat map for the current filters in the same answer. Sorts: `score`, `dueOn`,
        `title`, `status`. 409 `sample_source` on an install that shows sample data. The filters are declared here so
        a bad value is refused; ListQuery reads the same keys."""
        del project_id, category, origin, status, band, owner, cell
        page = await register.team_page(actor, q)
        return ok({**page, "data": [e.model_dump(by_alias=True, mode="json") for e in page["data"]]})

    @app.post(
        "/v1/risk/projects/{project_id}/risks",
        name="add_entry",
        tags=["risk"],
        status_code=201,
        response_model=Envelope[RiskEntry],
        responses={
            **ERRORS,
            200: {"model": Envelope[RiskEntry], "description": "The same create again: the saved risk."},
        },
        dependencies=[key, Depends(area_on)],
    )
    async def create_risk(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: RiskEntryIn, actor: Annotated[Actor, Depends(acting)], project_id: RecordId
    ) -> JSONResponse:
        """Adds a risk to the register with an audit entry. Send `id` (re_...) so a repeat is safe: the same body again
        answers 200 with the saved risk, and other values under that id 409 `already_created`. Scores come from
        `likelihood` and `impact` (and the residual pair); a score in the body is refused as an unknown field. A risk
        added to an approved project moves it to `changes_needed`. 400 `owner_not_member` for an owner outside the
        team; 404 for a project the team does not hold; 409 `sample_source` on an install that shows sample data."""
        status, made = await register.create(actor, project_id, body)
        return ok(made.model_dump(by_alias=True, mode="json"), status)

    @app.patch(
        "/v1/risk/projects/{project_id}/risks/{risk_id}",
        name="edit_entry",
        tags=["risk"],
        response_model=Envelope[RiskEntry],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def edit_risk(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: RiskEntryPatch, actor: Annotated[Actor, Depends(acting)], project_id: RecordId, risk_id: RecordId
    ) -> Any:
        """Changes the fields sent, from the `revision` the change was made from; scores are worked out again when a
        rating changes. A change to an approved project moves it to `changes_needed`. 409 `stale_revision` when someone
        changed the risk since, `sample_source` on an install that shows sample data; 400 `owner_not_member`; 404 for a
        risk the project does not hold."""
        return ok((await register.change(actor, project_id, risk_id, body)).model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/projects/{project_id}/risks/{risk_id}/close",
        name="close_entry",
        tags=["risk"],
        response_model=Envelope[RiskEntry],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def close_risk(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: RiskCloseIn, actor: Annotated[Actor, Depends(acting)], project_id: RecordId, risk_id: RecordId
    ) -> Any:
        """Closes the risk, kept in the register and left out of every open count. 409 `stale_revision` and
        `sample_source` as for a change; 404 for a risk the project does not hold."""
        return ok((await register.close(actor, project_id, risk_id, body)).model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/projects/{project_id}",
        name="get_project",
        tags=["risk"],
        response_model=Envelope[RiskProject],
        responses=ERRORS,
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def get_project(project_id: RecordId, actor: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The saved project with its `revision`, which an edit sends back. 404 when the acting team has no such
        project; 409 `sample_source` on an install that shows sample data."""
        return ok((await editing.read(actor, project_id)).model_dump(by_alias=True, mode="json"))

    @app.patch(
        "/v1/risk/projects/{project_id}",
        name="edit_project",
        tags=["risk"],
        response_model=Envelope[RiskProject],
        responses=ERRORS,
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def edit_project(  # pyright: ignore[reportUnusedFunction]
        request: Request, project_id: RecordId, body: RiskProjectEditIn, actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """Changes the fields sent (name, kind, subject, businessLine, usesAi, ownerUserId) and answers the project as
        saved, with its revision one higher, and one `risk_project.updated` audit entry naming each change from and
        to. A body that changes nothing answers the project as it is and writes nothing. `revision` is the one the
        form was filled from: 409 `stale_revision` (with the saved `revision`) when the project was saved since. The
        create's checks apply to what changes: 409 `name_taken` and `subject_taken` (with `projectId`), 400
        `validation_failed` on `ownerUserId`, `subject` or `businessLine`. A changed owner also needs `team.manage` (403
        `admin_required`). The knowledge base keeps the name it was
        made with. 404 when the acting team has no such project; 409 `sample_source` on an install that shows sample
        data."""
        saved = await editing.edit(actor, person_of(request, actor), calls, project_id, body)
        return ok(saved.model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/subject-options",
        name="subject_options",
        tags=["risk"],
        response_model=Envelope[SubjectOptions],
        responses=ERRORS,
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def subject_options(  # pyright: ignore[reportUnusedFunction]
        request: Request,
        actor: Annotated[Actor, Depends(acting)],
        *,
        search: Annotated[str | None, Query(max_length=120)] = None,
        cursor: Annotated[str | None, Query(max_length=10)] = None,
        limit: Annotated[int, Query(ge=2, le=50)] = 25,
        ids: Annotated[list[str] | None, Query(max_length=50)] = None,
    ) -> Any:
        """The agents and workflows a new project can stand for, searched by name as the caller lists them in
        agents-service; each id is `agent:<id>` or `workflow:<id>`. One already a project here is
        `disabled` with that project's name. `ids` labels stored choices. 409 `sample_source` on an install that shows
        sample data; 503 `agents_unavailable` when agents-service did not answer."""
        found = await picker.options(
            actor, person_of(request, actor), calls, search=search, cursor=cursor, limit=limit, ids=ids or []
        )
        return ok(found.model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/owner-options",
        name="owner_options",
        tags=["risk"],
        response_model=Envelope[OptionsPage],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def owner_options(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        actor: Annotated[Actor, Depends(acting)],
        *,
        search: Annotated[str | None, Query(max_length=120)] = None,
        cursor: Annotated[str | None, Query(max_length=10)] = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 25,
        ids: Annotated[list[str] | None, Query(max_length=50)] = None,
    ) -> Any:
        """Who a new project can be given to: the acting team's active people, searched by name or email. Each id is
        a user id, the value `ownerUserId` takes on POST /v1/risk/projects; `ids` labels a stored owner. Kept apart from
        GET /v1/settings/members/options, which answers member ids to reviewers.decide holders: this one answers user
        ids, sits behind the risk_area flag and needs risk.manage, as every risk route does. Both read the same
        store query."""
        offset, window = options_window(cursor, limit)
        rows = await people.store.people_options(
            actor.tenant_id, actor.team_id, search=search, ids=ids or [], offset=offset, limit=window, by_user=True
        )
        return ok(options_page([r.model_dump(by_alias=True) for r in rows], offset, limit))

    @app.get(
        "/v1/risk/inventory",
        name="inventory",
        tags=["risk"],
        response_model=Envelope[ListResult[InventoryEntry]],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def inventory(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        actor: Annotated[Actor, Depends(acting)],
        *,
        kind: Annotated[list[ProjectKind] | None, Query()] = None,
        provider: Annotated[list[str] | None, Query()] = None,
        risk_level: Annotated[list[LevelFilter] | None, Query(alias="riskLevel")] = None,
        source: Annotated[list[InventorySource] | None, Query()] = None,
    ) -> Any:
        """The acting team's AI systems: each saved risk project with its provider, model, version, owner and risk
        level, on the shared list contract, by name unless sorted. Filters and facets: `kind`, `provider`, `riskLevel`
        (`not_rated`: no level) and `source` (`built_here` for an agent or workflow of this install,
        else `added`), each given once per value with any value matching. The filters are declared here so a bad value
        is refused; ListQuery reads the same keys."""
        del kind, provider, risk_level, source
        page = await projects.inventory(actor.tenant_id, actor.team_id, q)
        return ok({**page, "data": [entry_out(r).model_dump(by_alias=True, mode="json") for r in page["data"]]})

    @app.get(
        "/v1/risk/inventory/{project_id}",
        name="inventory_entry",
        tags=["risk"],
        response_model=Envelope[InventoryEntry],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def inventory_entry(  # pyright: ignore[reportUnusedFunction]
        _: Tx, actor: Annotated[Actor, Depends(acting)], project_id: RecordId
    ) -> Any:
        """One AI system of the acting team's inventory; 404 for a project the team does not hold."""
        row = await projects.inventory_entry(actor.tenant_id, actor.team_id, project_id)
        if row is None:
            raise NotFound("No AI system with that id in this team's inventory.")
        return ok(entry_out(row).model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/provider-options",
        name="provider_options",
        tags=["risk"],
        response_model=Envelope[OptionsPage],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def provider_options(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        actor: Annotated[Actor, Depends(acting)],
        *,
        search: Annotated[str | None, Query(max_length=80)] = None,
        cursor: Annotated[str | None, Query(max_length=10)] = None,
        limit: Annotated[int, Query(ge=1, le=50)] = 25,
        ids: Annotated[list[str] | None, Query(max_length=50)] = None,
    ) -> Any:
        """Each provider the acting team's AI systems name, once, searched in any case: the id and the label are the
        provider as saved. A provider not listed is added by naming it on the create."""
        offset, window = options_window(cursor, limit)
        found = await projects.providers(
            actor.tenant_id, actor.team_id, search=search, ids=ids or [], offset=offset, limit=window
        )
        return ok(options_page([{"id": p, "label": p} for p in found], offset, limit))

    @app.get(
        "/v1/risk/business-lines",
        name="business_lines",
        tags=["risk"],
        response_model=Envelope[BusinessLinesOut],
        responses=ERRORS,
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def business_lines(actor: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """The acting team's business lines, in the order they were added: the list New project picks from. The same
        value Settings, AI Risk keeps."""
        return ok((await lines.list(actor)).model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/business-lines",
        name="add_business_line",
        tags=["risk"],
        response_model=Envelope[BusinessLinesOut],
        status_code=201,
        responses={
            **ERRORS,
            200: {
                "model": Envelope[BusinessLinesOut],
                "description": "The team already has the line; nothing changed.",
            },
        },
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def add_business_line(  # pyright: ignore[reportUnusedFunction]
        body: BusinessLineIn, actor: Annotated[Actor, Depends(acting)]
    ) -> JSONResponse:
        """Adds a business line to the acting team and answers the team's lines: 201 when added, 200 when the team
        already has it in any case. Needs `team.manage`; 409 `too_many_lines` past 50."""
        status, shown = await lines.add(actor, body.name)
        return ok(shown.model_dump(by_alias=True, mode="json"), status)

    @app.get(
        "/v1/risk/corpus",
        name="corpus",
        tags=["risk"],
        response_model=Envelope[RiskCorpus],
        responses=ERRORS,
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def read_corpus(request: Request, actor: Annotated[Actor, Depends(acting)]) -> Any:  # pyright: ignore[reportUnusedFunction]
        """Whether the team has a Policy library (its corpus), the knowledge base AI Risk answers from beside each
        project's documents, and
        whether the caller can read it: `none` (not created), `ready` (with its document count) or `missing` (its base
        was deleted in Knowledge). Any AI Risk user may read it; creating it needs `team.manage`."""
        return ok((await corpus.show(actor, person_of(request, actor), calls)).model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/corpus",
        name="create_corpus",
        tags=["risk"],
        status_code=201,
        response_model=Envelope[RiskCorpus],
        responses={
            **ERRORS,
            200: {"model": Envelope[RiskCorpus], "description": "The corpus the team already has, readable."},
        },
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def create_corpus(  # pyright: ignore[reportUnusedFunction]
        request: Request, body: RiskCorpusIn, actor: Annotated[Actor, Depends(acting)]
    ) -> JSONResponse:
        """Creates the team's Policy library, a knowledge base named "Policy library" made in Knowledge as the caller
        (who needs `knowledge.create` there), and sets it as the team's corpus. Needs `team.manage` in the acting
        team. Send a `requestId` of 20 lower-case letters or digits and keep it until a create succeeds: the same id
        again finds the base an interrupted create left and sets it, and a team that already has a readable corpus
        answers 200 with it. A deleted corpus is made again under a new `requestId`. 409 `sample_source` on an
        install that shows sample data; 409 `corpus_name_taken` when another base holds the name; 409 `id_retired`
        when the `requestId` named a base that was deleted, and `id_taken` when another base holds its id (nothing is
        made; send a new `requestId`); 503 `knowledge_unavailable` when Knowledge did not answer, with nothing left
        behind."""
        status, made = await corpus.create(actor, person_of(request, actor), calls, body)
        return ok(made.model_dump(by_alias=True, mode="json"), status)

    @app.post(
        "/v1/risk/projects/{project_id}/answers",
        name="ask_project",
        tags=["risk"],
        response_model=Envelope[RiskAnswer],
        responses=ERRORS,
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def ask_project(  # pyright: ignore[reportUnusedFunction]
        request: Request, body: RiskAskIn, actor: Annotated[Actor, Depends(acting)], project_id: RecordId
    ) -> Any:
        """One written answer from a project's documents and the Policy library, with citations that say which of
        the two each came from. Asked as the caller, who needs `knowledge.view` (403 otherwise). With no library, or
        one that cannot be read, it answers from the project's documents and says so in `notice`. 409
        `project_base_deleted` when the project's documents were deleted, `sample_source` on an install that shows
        sample data; 404 when the team has no such project; 429 `ask_limit` (with Retry-After) past the hourly limit
        per person, counted from the `risk.ask` audit entry each Ask writes; 503 `knowledge_unavailable` when
        Knowledge did not answer in time."""
        answered = await asking.project(actor, person_of(request, actor), calls, project_id, body.question)
        return ok(answered.model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/answers",
        name="ask_portfolio",
        tags=["risk"],
        response_model=Envelope[RiskAnswer],
        responses=ERRORS,
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def ask_portfolio(  # pyright: ignore[reportUnusedFunction]
        request: Request, body: RiskAskIn, actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """One written answer from the Policy library alone, never from a project's documents. Asked as the caller, who
        needs `knowledge.view`. 409 `corpus_not_set` when the team has no corpus, `corpus_missing` when it cannot be
        read, `sample_source` on an install that shows sample data; 429 `ask_limit` past the hourly limit per person;
        503 `knowledge_unavailable` when Knowledge did not answer in time."""
        answered = await asking.portfolio(actor, person_of(request, actor), calls, body.question)
        return ok(answered.model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/projects/{project_id}/hub",
        name="project_hub",
        tags=["risk"],
        response_model=Envelope[RiskProjectHub],
        responses=ERRORS,
        # The flag as a dependency too, so with the area off even a malformed id answers 404, never 400.
        dependencies=[key, Depends(area_flag)],
    )
    async def project_hub(  # pyright: ignore[reportUnusedFunction]
        request: Request, actor: Annotated[Actor, Depends(acting)], source: Source, project_id: RecordId
    ) -> Any:
        """One project's hub: its numbers, risk by category, documents by what triggers them, the latest activity, its
        assessments and the knowledge its drafts answer from. A saved project also names its knowledge base and the
        agent or workflow it stands for, by that one's current name (null when it could not be read in time;
        `removed` when it no longer exists). 404 when the team has no such project."""
        async with isolation.request_transaction():
            await require_risk(actor)
            hub = await source.project_hub(actor.tenant_id, actor.team_id, project_id)
        if hub is None:
            raise NotFound("No risk project with that id in this team.")
        if hub.subject is not None:
            read = await calls().subject_name(person_of(request, actor), hub.subject.kind, hub.subject.id)
            subject = RiskSubject(kind=hub.subject.kind, id=hub.subject.id, name=read.name, removed=read.removed)
            hub = hub.model_copy(update={"subject": subject})
        return ok(hub.model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/projects/{project_id}/documents",
        name="project_documents",
        tags=["risk"],
        response_model=Envelope[RequiredDocuments],
        responses=ERRORS,
        dependencies=[key, Depends(area_flag)],
    )
    async def project_documents(  # pyright: ignore[reportUnusedFunction]
        actor: Annotated[Actor, Depends(acting)], source: Source, project_id: RecordId
    ) -> Any:
        """The documents the project must file, grouped by what asks for them: every project, then personal data,
        a vendor or cloud, and AI or a model, as the project's intake answers and its uses-AI flag say. Each carries
        its status (`approved`, `in_review`, `drafting`, `rejected`, `not_started`), read from the review or
        draft that stands for it; the counts are the hub's. 404 when the team has no such project; 409
        `sample_source` on an install that shows sample data."""
        async with isolation.request_transaction():
            await require_risk(actor)
            if not stored:
                raise sample_refusal("Required documents")
            docs = await source.required_documents(actor.tenant_id, actor.team_id, project_id)
        if docs is None:
            raise NotFound("No risk project with that id in this team.")
        return ok(docs.model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/projects/{project_id}/evidence",
        name="project_evidence",
        tags=["risk"],
        response_model=Envelope[RiskEvidence],
        responses={
            **ERRORS,
            200: {"model": Envelope[RiskEvidence], "description": "The evidence file, as an attachment"},
        },
        dependencies=[key, Depends(area_flag)],
    )
    async def project_evidence(  # pyright: ignore[reportUnusedFunction]
        request: Request,
        actor: Annotated[Actor, Depends(acting)],
        source: Source,
        project_id: RecordId,
    ) -> JSONResponse:
        """One project's evidence as a JSON file to keep, wrapped as every other answer is: the project as its hub
        shows it, its documents as Knowledge
        lists them to the caller, its newest assessment and the team's audit entries about it. Needs the risk area
        and audit view, the same as the Audit page (403 `admin_required`). 409 `sample_source` on an install that
        shows sample data; 404 for a project the team does not hold; 422 `export_too_large` past
        EVIDENCE_DOCUMENTS documents or the audit export limit; 503 `knowledge_unavailable` when Knowledge did not
        answer. Each download leaves one audit entry, written after the file is read and never when it fails."""
        async with isolation.request_transaction():
            await require_risk(actor)
            await audit.require_view(actor)
            if not stored:
                raise Conflict("Sample data has no evidence to download.", code="sample_source")
            hub = await source.project_hub(actor.tenant_id, actor.team_id, project_id)
            if hub is None:
                raise NotFound("No risk project with that id in this team.")
            latest = await intake.latest(actor, project_id)
            entries = await audit.about(actor, "risk_project", project_id)
        # Knowledge is asked as the person, with no transaction open, so it decides which documents they may see.
        documents, notice = None, EVIDENCE_NOTICES["deleted"]
        if hub.kb_id is not None:
            try:
                read = await calls().documents(person_of(request, actor), hub.kb_id, EVIDENCE_DOCUMENTS)
            except ServiceUnreachable as e:
                raise ServiceUnavailable(KNOWLEDGE_UNREACHABLE, code="knowledge_unavailable") from e
            if read.outcome == "too_many":
                raise Unprocessable(
                    f"This project's knowledge base has more than {EVIDENCE_DOCUMENTS:,} documents, too many for one "
                    "evidence file.",
                    code="export_too_large",
                    details={"limit": EVIDENCE_DOCUMENTS},
                )
            documents, notice = read.rows, EVIDENCE_NOTICES.get(read.outcome)
        at = now_iso()
        counts = EvidenceCounts(audit_entries=len(entries), documents=None if documents is None else len(documents))
        made = RiskEvidence(
            generated_at=at, requested_by=actor.user_id, counts=counts, project=hub, documents=documents,
            documents_notice=notice, assessment=latest, audit_entries=entries,
        )  # fmt: skip
        detail: dict[str, JsonValue] = {
            "name": hub.project.name, "rows": len(entries), "documents": counts.documents, "format": "json",
        }  # fmt: skip
        async with isolation.request_transaction():
            await audit.record_about(actor, "risk_project.evidence_exported", "risk_project", project_id, detail)
        file = ok(made.model_dump(by_alias=True, mode="json"))
        file.headers["Content-Disposition"] = f'attachment; filename="{project_id}-evidence-{at[:10]}.json"'
        return file

    @app.get(
        "/v1/risk/assessments/{assessment_id}/draft",
        name="assessment_draft",
        tags=["risk"],
        response_model=Envelope[RiskAssessmentDraft],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def assessment_draft(
        _: Tx, actor: Annotated[Actor, Depends(acting)], source: Source, assessment_id: RecordId
    ) -> Any:  # pyright: ignore[reportUnusedFunction]
        """One assessment's draft: its questions, the drafted risks with their citations, and the cited passages. On
        saved data each question is one drafted item, approved once accepted or rewritten. 404 when the team has no
        such assessment or the assessment has no draft yet."""
        draft = (
            await drafting.read(actor, assessment_id)
            if stored
            else await source.draft(actor.tenant_id, actor.team_id, assessment_id)
        )
        if draft is None:
            raise NotFound("No risk assessment with that id in this team.")
        return ok(draft.model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/assessments/{assessment_id}/draft",
        name="make_draft",
        tags=["risk"],
        status_code=201,
        response_model=Envelope[RiskAssessmentDraft],
        responses={
            **ERRORS,
            200: {"model": Envelope[RiskAssessmentDraft], "description": "The same make again: the saved draft."},
        },
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def make_draft(  # pyright: ignore[reportUnusedFunction]
        request: Request, body: DraftMakeIn, actor: Annotated[Actor, Depends(acting)], assessment_id: RecordId
    ) -> Any:
        """Makes or remakes the assessment's draft: one cited answer per risk category from the project's documents and
        the Policy library, asked as the caller. 201 with the draft, 200 with it for the same `id` again; 409
        `id_taken` when the id belongs to another assessment, `sample_source` on an install that shows sample data;
        429 `ask_limit` when the caller has fewer asks left this hour than the draft has questions, before any is
        asked; 503 `knowledge_unavailable` when any answer failed, with nothing saved."""
        status, made = await drafting.make(actor, person_of(request, actor), calls, assessment_id, body)
        return ok(made.model_dump(by_alias=True, mode="json"), status)

    @app.post(
        "/v1/risk/assessments/{assessment_id}/draft/items/{item_id}/accept",
        name="accept_item",
        tags=["risk"],
        status_code=201,
        response_model=Envelope[RiskEntry],
        responses={
            **ERRORS,
            200: {"model": Envelope[RiskEntry], "description": "A second accept: the first one's entry."},
        },
        dependencies=[key, Depends(area_on)],
    )
    async def accept_drafted_risk(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: DraftAcceptIn, actor: Annotated[Actor, Depends(acting)], assessment_id: RecordId,
        item_id: RecordId,
    ) -> Any:  # fmt: skip
        """Adds the drafted risk to the register with the caller's category, likelihood and impact. 201 with the
        register entry, 200 with the same entry for a second accept; 409 `no_evidence` when no passage supports it
        (send it as a question instead), `sample_source` on a sample install; 404 when there is no such item."""
        status, entry = await drafting.accept(actor, assessment_id, item_id, body)
        return ok(entry.model_dump(by_alias=True, mode="json"), status)

    @app.post(
        "/v1/risk/assessments/{assessment_id}/draft/items/{item_id}/rewrite",
        name="rewrite_item",
        tags=["risk"],
        response_model=Envelope[DraftRisk],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def rewrite_drafted_risk(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: DraftRewriteIn, actor: Annotated[Actor, Depends(acting)], assessment_id: RecordId,
        item_id: RecordId,
    ) -> Any:  # fmt: skip
        """Saves the caller's own text for the drafted risk; no model call, not counted. 409 `sample_source` on a
        sample install; 404 when there is no such item."""
        return ok((await drafting.rewrite(actor, assessment_id, item_id, body)).model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/assessments/{assessment_id}/draft/items/{item_id}/regenerate",
        name="regenerate_item",
        tags=["risk"],
        response_model=Envelope[DraftRisk],
        responses=ERRORS,
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def regenerate_drafted_risk(  # pyright: ignore[reportUnusedFunction]
        request: Request, actor: Annotated[Actor, Depends(acting)], assessment_id: RecordId, item_id: RecordId
    ) -> Any:
        """Asks Knowledge the item's question again as the caller, counted once against the hourly limit. 429
        `ask_limit`, 503 `knowledge_unavailable` with the item unchanged, 409 `sample_source` on a sample install; 404
        when there is no such item."""
        made = await drafting.regenerate(actor, person_of(request, actor), calls, assessment_id, item_id)
        return ok(made.model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/assessments/{assessment_id}/draft/items/{item_id}/ask",
        name="ask_item",
        tags=["risk"],
        response_model=Envelope[DraftRisk],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def ask_about_drafted_risk(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: DraftAskIn, actor: Annotated[Actor, Depends(acting)], assessment_id: RecordId, item_id: RecordId
    ) -> Any:
        """Sends the drafted risk to the project team as a question: a waiting question review on the assessment and
        one review request event. Not counted. 409 `already_sent` for an item sent before, `sample_source` on a
        sample install; 404 when there is no such item."""
        return ok((await drafting.ask(actor, assessment_id, item_id, body)).model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/projects/{project_id}/assessments",
        name="submit_assessment",
        tags=["risk"],
        status_code=201,
        response_model=Envelope[RiskAssessment],
        responses={
            **ERRORS,
            200: {"model": Envelope[RiskAssessment], "description": "The same intake again: the saved assessment."},
        },
        dependencies=[key, Depends(area_on)],
    )
    async def submit_assessment(  # pyright: ignore[reportUnusedFunction]
        _: Tx, actor: Annotated[Actor, Depends(acting)], project_id: RecordId, body: AssessmentIn
    ) -> JSONResponse:
        """Saves the five answers of a project's assessment intake and sets the project's risk level from their points,
        on the bands the assessment form lists, so the Portfolio and the AI inventory read it. Personal data answered
        yes adds a privacy review, a vendor model answered yes a vendor review, each waiting. A client that sends its
        own `id` may retry: the same answers again answer 200 with the saved assessment, other answers 409
        `already_created`. 400 `validation_failed` naming a missing or unknown answer; 404 for a project the team
        does not hold; 409 `sample_source` on an install that shows sample data."""
        status, made = await intake.submit(actor, project_id, body)
        return ok(made.model_dump(by_alias=True, mode="json"), status)

    @app.get(
        "/v1/risk/assessment-form",
        name="assessment_form",
        tags=["risk"],
        response_model=Envelope[AssessmentForm],
        responses=ERRORS,
        dependencies=[key, Depends(area_on_no_tx)],
    )
    async def get_assessment_form() -> Any:  # pyright: ignore[reportUnusedFunction]
        """The assessment's questions in the order they are asked, each answer with its words and points; the risk
        levels highest first with the lowest points of each band and whether a new project may start at it; and the
        words for a project with no level. Every screen and the command line read this list, so none offers an answer
        the intake refuses."""
        return ok(assessment_form().model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/projects/{project_id}/assessments",
        name="list_assessments",
        tags=["risk"],
        response_model=Envelope[ListResult[PastAssessment]],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def list_assessments(  # pyright: ignore[reportUnusedFunction]
        _: Tx,
        q: ListQuery,
        actor: Annotated[Actor, Depends(acting)],
        project_id: RecordId,
    ) -> Any:
        """One page of the project's assessments on the shared list contract, newest first, each with its answers,
        level and reviews. 404 for a project the team does not hold."""
        page = await intake.history(actor, project_id, q)
        return ok({**page, "data": [a.model_dump(by_alias=True, mode="json") for a in page["data"]]})

    @app.get(
        "/v1/risk/projects/{project_id}/assessments/{assessment_id}",
        name="get_assessment",
        tags=["risk"],
        response_model=Envelope[RiskAssessment],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def get_assessment(  # pyright: ignore[reportUnusedFunction]
        _: Tx, actor: Annotated[Actor, Depends(acting)], project_id: RecordId, assessment_id: RecordId
    ) -> Any:
        """One past assessment, in the shape of the latest one, with the level the project holds now. 404 when the
        project, in this team, holds no such assessment."""
        return ok((await intake.one(actor, project_id, assessment_id)).model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/projects/{project_id}/sign-off",
        name="request_sign_off",
        tags=["risk"],
        response_model=Envelope[RiskProject],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def request_sign_off(  # pyright: ignore[reportUnusedFunction]
        _: Tx, body: SignOffIn, actor: Annotated[Actor, Depends(acting)], project_id: RecordId
    ) -> Any:
        """Sends the project for sign-off: a waiting sign-off review on its latest assessment, the project moved to In
        review, one audit entry and one review request for the Reviews queue. Send `id` (rr_...) so a retry opens one
        review. From Changes needed it also asks again for each rejected privacy or vendor review. 409 `no_assessment`
        before the first assessment, `sign_off_waiting` while one waits, `already_approved` on an approved project,
        `sample_source` on an install that shows sample data; 404 for a project the team does not hold."""
        return ok((await sign_offs.request(actor, project_id, body)).model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/projects/{project_id}/activity",
        name="project_activity",
        tags=["risk"],
        response_model=Envelope[ListResult[RiskActivityEntry]],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def project_activity(  # pyright: ignore[reportUnusedFunction]
        _: Tx, q: ListQuery, actor: Annotated[Actor, Depends(acting)], project_id: RecordId
    ) -> Any:
        """One page of the audit entries about this project on the shared list contract, newest first, in the Audit
        page's shape. Needs audit view as well, the same as the Audit page (403 `admin_required`); 404 for a project
        the team does not hold."""
        if await projects.one(actor.tenant_id, actor.team_id, project_id) is None:
            raise NotFound("No risk project with that id in this team.")
        page = await audit.page(actor, {"target_kind": "risk_project", "target_id": project_id}, q)
        return ok({"data": page["data"], "pagination": page["pagination"], "facets": {}})

    @app.get(
        "/v1/risk/projects/{project_id}/assessment",
        name="latest_assessment",
        tags=["risk"],
        response_model=Envelope[RiskAssessment | None],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def latest_assessment(  # pyright: ignore[reportUnusedFunction]
        _: Tx, actor: Annotated[Actor, Depends(acting)], project_id: RecordId
    ) -> Any:
        """The project's newest assessment, with the level the project holds now and whether a team admin set it by
        hand; null before its first. 404 when the team holds no such project."""
        found = await intake.latest(actor, project_id)
        return ok(found.model_dump(by_alias=True, mode="json") if found else None)

    @app.put(
        "/v1/risk/projects/{project_id}/risk-level",
        name="set_level",
        tags=["risk"],
        response_model=Envelope[RiskLevelOut],
        responses=ERRORS,
        dependencies=[key, Depends(area_on)],
    )
    async def set_level(  # pyright: ignore[reportUnusedFunction]
        _: Tx, actor: Annotated[Actor, Depends(acting)], project_id: RecordId, body: RiskLevelIn
    ) -> Any:
        """Sets the project's risk level by hand, with the reason the audit entry keeps beside the level before and
        after. A team admin (`team.manage`) only, 403 `admin_required` otherwise; 400 `validation_failed` with no
        reason; 404 for a project the team does not hold; 409 `sample_source` on an install that shows sample data."""
        return ok((await intake.set_level(actor, project_id, body)).model_dump(by_alias=True, mode="json"))


# The scope a service token needs to hand a review decision back: tools-service's, for the deciding person.
DECIDE_SCOPE = "risk:manage"


def install_risk_decision_route(
    app: FastAPI,
    settings: Settings,
    bearer: Callable[..., Awaitable[str]] | Callable[..., str],
    signs: Callable[[str], bool],
    service_of: Callable[[str], Awaitable[Any]],
    *,
    assessments: RiskAssessments,
    checker: Checker,
) -> None:
    """POST /v1/risk/reviews/{review_id}/decision, called by tools-service's system tool when someone decides a review
    in the Reviews queue. Registered after the service readers exist, which `install_risk_routes` runs before."""
    decisions = Decisions(assessments, checker)

    @app.post(
        "/v1/risk/reviews/{review_id}/decision",
        name="decide_review",
        tags=["risk"],
        response_model=Envelope[DecisionOut],
        responses=ERRORS,
    )
    async def decide_risk_review(  # pyright: ignore[reportUnusedFunction]
        body: DecisionIn,
        review_id: Annotated[ReviewId, Path()],
        token: Annotated[str, Depends(bearer)],
    ) -> Any:
        """Applies a decision on one review of a risk project's assessment for the person who made it, and moves the
        project by the status rules. Only a service token holding `risk:manage` may call it (tools-service's); a person
        or another service is refused 403 `service_required` or `scope_required`. 403 `asker_may_not_decide` when the
        person asked for the review and does not hold Approvals decide, `decider_lacks_risk` when they do not manage AI
        Risk; either refusal asks the review again under a new id. 200 `applied` once saved, and again for the same
        decision; 200 `not_needed` for a review that ended, was asked again or decided the other way, or a project that
        is gone, with nothing changed; 409 `sample_source` on an install that shows sample data, which saves no reviews.
        No request transaction: a refusal saves the new request before answering 403."""
        if not settings.feature_flags.on("risk_area"):
            raise NotFound("Not found.")
        if settings.risk_source != "stored":
            raise Conflict("AI Risk shows sample data here, so no review is saved to decide.", code="sample_source")
        if not signs(token):
            raise Forbidden("Only the Reviews queue's tool may decide an AI Risk review.", code="service_required")
        svc = await service_of(token)
        if DECIDE_SCOPE not in svc.scopes:
            raise Forbidden(f"This service token does not hold the {DECIDE_SCOPE} scope.", code="scope_required")
        if svc.team_id is None:
            raise ValidationFailed("A decision acts in its token's team.", code="team_required")
        outcome = await decisions.decide(svc.tenant_id, svc.team_id, review_id, body, request_id=new_id("req"))
        return ok(DecisionOut(outcome=outcome).model_dump(by_alias=True, mode="json"))
