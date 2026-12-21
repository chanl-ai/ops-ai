"""The Risk area's routes: GET /v1/risk/portfolio, /v1/risk/projects/{id}, /v1/risk/projects/{id}/hub,
/v1/risk/assessments/{id}/draft, /v1/risk/subject-options, /v1/risk/owner-options, /v1/risk/business-lines and
/v1/risk/corpus, POST /v1/risk/projects, /v1/risk/projects/{id}/answers, /v1/risk/answers, /v1/risk/business-lines and
/v1/risk/corpus, and PATCH /v1/risk/projects/{id}.

Each acts in one team, chosen as every team route chooses it (`acting`: X-Team-Id among the caller's teams, else 403),
and reads through the source on `app.state.risk_source` (ops_platform.risk). The routes are always registered, so the
committed OpenAPI document does not depend on the install's flags; with risk_area off each answers 404, as a route that
does not exist would. The area adds no cell to the roles grid yet, so reading it needs `access.manage` in the acting
team (403 `admin_required` otherwise); a cell of its own comes with stored assessments. Only a person uses the area: an
API key in either header is refused 401 `person_sign_in_required` before any credential is read.

The create, the hub, the corpus and the Ask call kb-service and agents-service as the person
(`ops_platform.as_person`), so they take no request transaction: no other service is called while a platform
transaction is open. Creating the corpus also needs `team.manage` in the acting team, checked after the sample check.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, Path, Query, Request
from fastapi.responses import JSONResponse

from ops_identity.fastapi import Tx
from ops_identity.resolve import is_api_key
from ops_service_kit.errors import NotFound, Unauthorized
from ops_service_kit.http import Envelope, OptionsPage, error_responses, ok, options_page, options_window
from ops_service_kit.settings import Settings
from ops_store import isolation

from ..as_person import Person, PersonCalls
from ..risk import RiskAssessmentDraft, RiskPortfolio, RiskProjectHub, RiskSource, RiskSubject, risk_source
from ..risk_ask import Asking, RiskAnswer, RiskAskIn
from ..risk_corpus import RiskCorpus, RiskCorpusIn, TeamCorpus
from ..risk_lines import BusinessLineIn, BusinessLines, BusinessLinesOut
from ..risk_projects import ProjectCreate, ProjectEdit, RiskProject, RiskProjectEditIn, RiskProjectIn
from ..risk_subjects import SubjectOptions, SubjectPicker
from ..store.members import Actor
from ..store.policies import PolicyStore
from ..store.risk_projects import RiskProjects
from ..teams import Members

RecordId = Annotated[str, Path(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")]
Source = Annotated[RiskSource, Depends(risk_source)]


ERRORS = error_responses()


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
    policy_store: PolicyStore,
) -> None:
    # Signed in first, so a caller with no credentials gets 401 as on every other route, never a 404 that
    # tells them whether the area is on. Tx comes first so `acting` reads inside the request's one transaction;
    # FastAPI caches both, so the route gets the same transaction and actor. The flag is checked before the cell, so
    # an install with the area off answers 404 to everyone and a refusal never says the area exists. The cell is read
    # from the roles the database holds now (`require_admin`), so a demoted admin loses the area at once.
    def flag_on() -> None:
        if not settings.feature_flags.on("risk_area"):
            raise NotFound("Not found.")

    async def gate(actor: Actor) -> None:
        flag_on()
        await people.require_admin(actor, "access", "manage")

    # Signed in first (401 before 404), then the flag; no transaction of its own, as `acting` is cached.
    async def area_flag(_: Annotated[Actor, Depends(acting)]) -> None:
        flag_on()

    async def area_on(_tx: Tx, actor: Annotated[Actor, Depends(acting)]) -> None:
        await gate(actor)

    # The routes that call another service take no request transaction: the create runs the gate in its own, and the
    # hub runs it in the one short transaction its project read shares, ended before agents-service is asked.
    async def area_on_no_tx(actor: Annotated[Actor, Depends(acting)]) -> None:
        await gate(actor)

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
    corpus = TeamCorpus(policy_store, people, stored=stored)
    asking = Asking(projects, corpus)
    picker = SubjectPicker(projects, stored=stored)
    key = Depends(person_only)
    on = Depends(area_on)
    on_no_tx = Depends(area_on_no_tx)

    @app.get(
        "/v1/risk/portfolio",
        name="portfolio",
        tags=["risk"],
        response_model=Envelope[RiskPortfolio],
        responses=ERRORS,
        dependencies=[key, on],
    )
    async def portfolio(_: Tx, actor: Annotated[Actor, Depends(acting)], source: Source) -> Any:  # pyright: ignore[reportUnusedFunction]
        """Every project the team's second line reviews: the headline numbers, the weekly trend, risk by business line
        and by category, what needs a decision, and the projects, highest residual risk first."""
        return ok((await source.portfolio(actor.tenant_id, actor.team_id)).model_dump(by_alias=True, mode="json"))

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
        dependencies=[key, on_no_tx],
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

    @app.get(
        "/v1/risk/projects/{project_id}",
        name="get_project",
        tags=["risk"],
        response_model=Envelope[RiskProject],
        responses=ERRORS,
        dependencies=[key, on_no_tx],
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
        dependencies=[key, on_no_tx],
    )
    async def edit_project(  # pyright: ignore[reportUnusedFunction]
        request: Request, project_id: RecordId, body: RiskProjectEditIn, actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """Changes the fields sent (name, kind, subject, businessLine, usesAi, ownerUserId) and answers the project as
        saved, with its revision one higher, and one `risk_project.updated` audit entry naming each change from and
        to. A body that changes nothing answers the project as it is and writes nothing. `revision` is the one the
        form was filled from: 409 `stale_revision` (with the saved `revision`) when the project was saved since. The
        create's checks apply to what changes: 409 `name_taken` and `subject_taken` (with `projectId`), 400
        `validation_failed` on `ownerUserId`, `subject` or `businessLine`. The knowledge base keeps the name it was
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
        dependencies=[key, on_no_tx],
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
        dependencies=[key, on],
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
        ids, sits behind the risk_area flag and needs access.manage, as every risk route does. Both read the same
        store query."""
        offset, window = options_window(cursor, limit)
        rows = await people.store.people_options(
            actor.tenant_id, actor.team_id, search=search, ids=ids or [], offset=offset, limit=window, by_user=True
        )
        return ok(options_page([r.model_dump(by_alias=True) for r in rows], offset, limit))

    @app.get(
        "/v1/risk/business-lines",
        name="business_lines",
        tags=["risk"],
        response_model=Envelope[BusinessLinesOut],
        responses=ERRORS,
        dependencies=[key, on_no_tx],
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
        dependencies=[key, on_no_tx],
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
        dependencies=[key, on_no_tx],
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
        dependencies=[key, on_no_tx],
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
        dependencies=[key, on_no_tx],
    )
    async def ask_project(  # pyright: ignore[reportUnusedFunction]
        request: Request, body: RiskAskIn, actor: Annotated[Actor, Depends(acting)], project_id: RecordId
    ) -> Any:
        """One written answer from a project's documents and the Policy library, with citations that say which of
        the two each came from. Asked as the caller, who needs `knowledge.view` (403 otherwise). With no library, or
        one that cannot be read, it answers from the project's documents and says so in `notice`. 409
        `project_base_deleted` when the project's documents were deleted, `sample_source` on an install that shows
        sample data; 404 when the team has no such project; 503 `knowledge_unavailable` when Knowledge did not answer
        in time."""
        answered = await asking.project(actor, person_of(request, actor), calls, project_id, body.question)
        return ok(answered.model_dump(by_alias=True, mode="json"))

    @app.post(
        "/v1/risk/answers",
        name="ask_portfolio",
        tags=["risk"],
        response_model=Envelope[RiskAnswer],
        responses=ERRORS,
        dependencies=[key, on_no_tx],
    )
    async def ask_portfolio(  # pyright: ignore[reportUnusedFunction]
        request: Request, body: RiskAskIn, actor: Annotated[Actor, Depends(acting)]
    ) -> Any:
        """One written answer from the Policy library alone, never from a project's documents. Asked as the caller, who
        needs `knowledge.view`. 409 `corpus_not_set` when the team has no corpus, `corpus_missing` when it cannot be
        read, `sample_source` on an install that shows sample data; 503 `knowledge_unavailable` when Knowledge did
        not answer in time."""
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
            await gate(actor)
            hub = await source.project_hub(actor.tenant_id, actor.team_id, project_id)
        if hub is None:
            raise NotFound("No risk project with that id in this team.")
        if hub.subject is not None:
            read = await calls().subject_name(person_of(request, actor), hub.subject.kind, hub.subject.id)
            subject = RiskSubject(kind=hub.subject.kind, id=hub.subject.id, name=read.name, removed=read.removed)
            hub = hub.model_copy(update={"subject": subject})
        return ok(hub.model_dump(by_alias=True, mode="json"))

    @app.get(
        "/v1/risk/assessments/{assessment_id}/draft",
        name="assessment_draft",
        tags=["risk"],
        response_model=Envelope[RiskAssessmentDraft],
        responses=ERRORS,
        dependencies=[key, on],
    )
    async def assessment_draft(
        _: Tx, actor: Annotated[Actor, Depends(acting)], source: Source, assessment_id: RecordId
    ) -> Any:  # pyright: ignore[reportUnusedFunction]
        """One assessment's draft: its questions, the drafted risks of the open question with their citations, and the
        cited passages. 404 when the team has no such assessment."""
        draft = await source.draft(actor.tenant_id, actor.team_id, assessment_id)
        if draft is None:
            raise NotFound("No risk assessment with that id in this team.")
        return ok(draft.model_dump(by_alias=True, mode="json"))
