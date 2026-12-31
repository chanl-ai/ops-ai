"""kb-service's FastAPI app: department knowledge bases, their file sources, and passages cited by page and section
(the surface is in docs/services/kb-service/overview.md, at the paths apps/console's knowledge-http.ts
calls)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Annotated, Literal, cast

import httpx
from fastapi import APIRouter, Body, Depends, FastAPI, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import Field

from ops_access import can
from ops_documents_client import DocumentsClient
from ops_identity import (
    Auth,
    CurrentCaller,
    CurrentPrincipal,
    CurrentService,
    CurrentTenantCaller,
    ServiceClient,
    install_auth,
)
from ops_identity.fastapi import Tx
from ops_service_kit.background import BackgroundHealthOut
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import (
    Envelope,
    In,
    JsonValue,
    ListResult,
    OptionsPage,
    Out,
    error_body,
    error_responses,
    install_error_handlers,
    ok,
    operation_id,
)
from ops_service_kit.listing import ListParams, ListQuery
from ops_service_kit.model_calls import ModelCalls
from ops_service_kit.settings import Settings
from ops_store import background, isolation
from ops_store.audit import AUDIT_SCOPE
from ops_store.background import LOCAL as LOCAL_BEATS
from ops_store.background import report as background_report
from ops_store.outbox import run_relay
from ops_store.team_scope import acting_team_of, set_acting_team

from . import cleanup, jobs, questions
from .agents import AgentDirectory, AgentsUsage
from .ai import AiClients, models_clients
from .embedding import Backlog, Embedder, ModelsEmbedder, keep_embedding
from .files import FileIntake, file_intake
from .jobs_routes import jobs_router
from .people import PeopleDirectory, PlatformPeople
from .query_steps import ModelsQuery, QueryModel
from .readings import DocumentsReadings, Readings
from .schedule import keep_syncing
from .schemas import (
    AddDocumentsIn,
    AddedDocuments,
    AddedFile,
    AiApprovalIn,
    AiEstimate,
    AnswersIn,
    AttachIn,
    BasesAnswer,
    BulkIn,
    BulkOut,
    ChangeList,
    CreatedSource,
    DecideIn,
    DocumentList,
    DraftEdit,
    FileIdsIn,
    FlagIn,
    FlagStatusIn,
    Item,
    ItemCard,
    ItemChunk,
    ItemFlag,
    ItemText,
    ItemWithDetail,
    KnowledgeBase,
    KnowledgeBaseDetail,
    KnowledgeBaseIn,
    KnowledgeBasePatch,
    KnowledgeBaseRow,
    KnowledgeChange,
    Lookups,
    NamedRef,
    OutdatedIn,
    OwnerIn,
    PageIn,
    PlaygroundAnswer,
    PluginSource,
    PreviewIn,
    PreviewSplitIn,
    QueryIn,
    RefreshRuns,
    RetireIn,
    ReviewByIn,
    ScopesIn,
    ScopesPage,
    SearchIn,
    SearchOut,
    Source,
    SourceDetail,
    SourceIn,
    SourceKind,
    SourcePatch,
    SourcePreview,
    SourceRow,
    SplitPreview,
    SyncIn,
    SyncRun,
    TitleLookup,
    Tombstone,
    TombstonesIn,
    VerifyIn,
    WrittenItem,
    WrittenItemIn,
)
from .search import HybridRetriever
from .service import BaseInput, ItemInput, KnowledgeService, RunView, SourceInput, SourcePatchInput, Who
from .store import AsyncEngine, KnowledgeStore, reachable
from .store.knowledge import SourceGone, heartbeats, outbox_relay
from .store.unit_words import UnitWordStore
from .store.vectors import PgVectorStore
from .tool_sources import ToolReader
from .word_fill import keep_filling


class Health(Out):
    status: str
    reason: str | None = None
    # Knowledge units with no vector of the environment's embedding model at the last embedding pass, every tenant.
    units_not_embedded: int | None = None


# The headers that say who a person is, passed on when kb-service asks another service as them.
FORWARDED = ("authorization", "x-api-key", "x-dev-user", "x-team-id")


def person_headers(request: Request) -> dict[str, str]:
    return {k: v for k in FORWARDED if (v := request.headers.get(k))}


async def who(p: CurrentCaller, held: Annotated[dict[str, str] | None, Depends(person_headers)] = None) -> Who:
    """The caller; what it may change is `can()`'s, from its verified roles. The provisioning service may call
    with a token scoped to one team; like any service it needs `knowledge:view` even to read."""
    if p.kind == "service":
        can(p, "knowledge", "view", what="knowledge")
    # A person, key or dev caller reads as the team it acts in; a service reads the tenant's, as
    # knowledge_reader says.
    set_acting_team(acting_team_of(p, services=False))
    credentials = {} if p.kind == "service" else (held or {})
    return Who(tenant_id=p.tenant_id, email=p.email or p.sub, team_id=p.team_id, caller=p, credentials=credentials)


Caller = Annotated[Who, Depends(who)]


async def person(_: CurrentPrincipal, caller: Caller) -> Who:
    """`who` for a route only people and API keys use: a service token is refused (403 `scope_required`)."""
    return caller


Person = Annotated[Who, Depends(person)]


async def knowledge_reader(p: CurrentTenantCaller) -> Who:
    """Knowledge-base refs and search: a person with knowledge.view in their team reads their team's
    bases and those no team owns; a service holding `knowledge:view` reads the tenant's, by the ids it already checked
    against its agent's grants, so no team is needed (a workflow worker acts with none)."""
    if p.kind == "service":
        can(p, "knowledge", "view", what="knowledge")
    else:
        can(p, "knowledge", "view", team=p.team_id, what="knowledge")
    set_acting_team(acting_team_of(p, services=False))
    return Who(tenant_id=p.tenant_id, email=p.email or p.sub, team_id=p.team_id, caller=p)


KnowledgeReader = Annotated[Who, Depends(knowledge_reader)]
# Every read of a base, its sources and runs answers whom search answers: a person refused search is refused these
# too, with the same check, since each names documents, file ids or quotes. A route keeps `Caller` or `Person` for
# what it already did (forwarded credentials, refusing services).
SEARCHERS = [Depends(knowledge_reader)]
Page = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(alias="pageSize", ge=1, le=100)]


def _redescribed(payload: Mapping[str, JsonValue]) -> tuple[str, str] | None:
    """The reader version and settings key of a reading a retry described more of, from its reading.finished."""
    version, key = payload.get("readerVersion"), payload.get("settingsKey")
    if payload.get("redescribed") is not True or not isinstance(version, str) or not isinstance(key, str):
        return None
    return version, key


def agents_usage(settings: Settings) -> AgentsUsage:
    """agents-service's "used by", asked once within `kb_used_by_timeout_s`: a list or page then answers without it."""
    agents = settings.endpoint("agents").model_copy(update={"timeout_s": settings.kb_used_by_timeout_s, "retries": 0})
    once = settings.model_copy(update={"agents": agents})
    return AgentsUsage(ServiceClient.for_settings(once, service="kb", audience="agents", scopes=["agents:view"]))


def platform_people(settings: Settings) -> PlatformPeople | None:
    """platform-service's directory of names, for the owner a base, a source or a document shows; None on a stack with
    no platform-service, where the stored owner is shown as it is."""
    if settings.platform is None:
        return None
    # One short try, as agents_usage does: a slow directory leaves the stored owner shown instead of holding every page
    # for the endpoint's timeout and retries.
    platform = settings.endpoint("platform").model_copy(
        update={"timeout_s": settings.kb_people_timeout_s, "retries": 0}
    )
    short = settings.model_copy(update={"platform": platform})
    return PlatformPeople(
        ServiceClient.for_settings(short, service="kb", audience="platform", scopes=["settings:view"])
    )


def _tools_service(settings: Settings) -> ToolReader | None:
    """tools-service's gateway, for "tool" sources: the declared sources and one call per list page or item."""
    # An install with no plugin (Settings.plugins) has no tool sources: kb-service then calls no tools route at all.
    if not settings.plugins or settings.tools is None:
        return None
    scopes = ["tools:view", "tools:run", "knowledge:run"]
    return ToolReader(
        ServiceClient.for_settings(settings, service="kb", audience="tools", scopes=scopes), key_prefix="kbcall"
    )


def _platform_service(settings: Settings) -> ServiceClient | None:
    """platform-service's internal port, which keeps the account's audit log; None on a stack without it."""
    if settings.platform is None:
        return None
    return ServiceClient.for_settings(
        settings, service="kb", audience="platform", scopes=[AUDIT_SCOPE], endpoint="platform_internal"
    )


def _models_http(settings: Settings) -> tuple[httpx.AsyncClient, str] | None:
    """models-service on its endpoint, with kb-service's own model key; None when this stack has no models-service or
    no key for kb-service. Called with that key, not a service token, so it is not a ServiceClient."""
    if settings.models is None or settings.models_key is None:
        return None
    http = httpx.AsyncClient(base_url=settings.models.base, timeout=settings.models.timeout_s)
    return http, settings.models_key.get_secret_value()


def _embedder(settings: Settings) -> Embedder | None:
    """The environment's embedding model through models-service; None without it, and search then runs on keywords
    and says why."""
    if (models := _models_http(settings)) is None:
        return None
    return ModelsEmbedder(ModelCalls(*models), settings.embedding_alias, settings.embedding_width)


def _query_model(settings: Settings) -> QueryModel | None:
    """Rerank and rewrite through models-service; None without it, and a base asking for them is searched without
    them, saying why."""
    if (models := _models_http(settings)) is None:
        return None
    return ModelsQuery(ModelCalls(*models, margin_s=settings.models_deadline_margin_s))


def _ai_clients(settings: Settings) -> AiClients | None:
    """The sources' AI steps through models-service with kb-service's own key; None without either."""
    if settings.models is None or settings.models_key is None:
        return None
    return models_clients(settings.models, settings.models_key.get_secret_value())


def _events_service(settings: Settings) -> ServiceClient:
    """agents-service, which runs the workflows that listen to kb-service's events (a source that keeps failing)."""
    return ServiceClient.for_settings(settings, service="kb", audience="agents", scopes=["events:emit"])


def _documents_service(settings: Settings) -> Readings | None:
    """documents-service, which reads every file a source holds; unset, file sources cannot be indexed."""
    if settings.documents is None:
        return None
    return DocumentsReadings(
        DocumentsClient.from_settings(settings, service="kb", scopes=["documents:view", "documents:run"])
    )


# The events documents-service sends here: a file's reading ended, done or failed.
READING_EVENTS = ("reading.finished", "reading.failed")


class EventIn(In):
    """A service event, as documents-service's relay sends it: the tenant and team come from the token."""

    name: str = Field(min_length=1, max_length=120)
    key: str = Field(min_length=1, max_length=200)
    team_id: str = Field(min_length=1, max_length=64)
    # Each event name carries its own fields (a reading's `fileId`), so any JSON object.
    payload: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    actor: str | None = None


class EventOut(Out):
    name: str
    key: str
    # handled: this service acts on the event; unhandled: it does not.
    status: Literal["handled", "unhandled"]
    # Records written during the call. The documents of a reading are indexed after it, and counted in `queued`.
    items: int
    # Documents a job indexes after this call.
    queued: int


def _sync_status(runs: list[RunView]) -> int:
    """202 while any run is still queued, 200 once all have ended."""
    return 202 if any(r["status"] == "queued" for r in runs) else 200


def create_kb_app(
    engine: AsyncEngine,
    *,
    auth: Auth | None = None,
    files: FileIntake | None = None,
    agents: AgentDirectory | None = None,
    people: PeopleDirectory | None = None,
    tools: ToolReader | None = None,
    readings: Readings | None = None,
    schedule: bool = True,
    platform: ServiceClient | None = None,
    events_to: ServiceClient | None = None,
    embedder: Embedder | None = None,
    ai_clients: AiClients | None = None,
    query_model: QueryModel | None = None,
) -> FastAPI:
    """`auth` resolves callers through ops_identity's shared dependency; by default built from Settings for audience
    "kb". An admin administers the knowledge bases and sources of the teams it is admin of, and no others (there is
    no tenant-wide role yet). `files` stores uploads; by default files-service when Settings().files is set,
    else under kb_files_dir. `agents` says which agents cite each base; by default agents-service at
    Settings().agents. `platform` receives the audit entries of settings changes; by default platform-service's
    internal port when Settings().platform is set, else the entries wait in the outbox."""
    reader = tools or _tools_service(Settings())
    readings = readings or _documents_service(Settings())
    audit_log = platform or _platform_service(Settings())
    events = events_to or _events_service(Settings())
    embedder = embedder or _embedder(Settings())
    ai_clients = ai_clients or _ai_clients(Settings())
    query_model = query_model or _query_model(Settings())
    vectors = PgVectorStore(engine)
    backlog = Backlog()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        # The knowledge schedule runs where tool sources or files can be read: it syncs tool sources and asks again
        # for the readings items still wait on, in case a reading.finished event was missed.
        stop = asyncio.Event()
        runs = (reader is not None or readings is not None) and schedule
        beat = asyncio.create_task(keep_syncing(service, stop)) if runs else None
        service.worker = jobs.worker(service, beats=heartbeats(engine)) if schedule else None
        service.readers = jobs.readers(service, beats=heartbeats(engine)) if schedule else None
        targets = {k: v for k, v in (("platform", audit_log), ("agents", events)) if v is not None}
        hand_off = asyncio.create_task(run_relay(outbox_relay(engine, targets), key="kb_relay", stop=stop))
        embeds = (
            asyncio.create_task(keep_embedding(service.store, vectors, embedder, backlog, stop))
            if embedder is not None and schedule
            else None
        )
        try:
            # Jobs run on the supervisor: leaving it cancels them, and the runner gives each back.
            async with background.supervisor():
                if service.worker is not None and service.readers is not None:
                    await background.start(service.worker.poll(), key="knowledge_job")
                    await background.start(service.readers.poll(), key="knowledge_job")
                    await background.start(service.claim_queued(), key="knowledge_job")
                if schedule:
                    # Cancelled at stop: a batch that has not committed is split again by the next pass.
                    await background.start(keep_filling(service.store, UnitWordStore(engine), stop), key="kb_words")
                try:
                    yield
                finally:
                    service.worker = service.readers = None
        finally:
            stop.set()
            tasks = {t for t in (beat, hand_off, embeds) if t is not None}
            if tasks:
                # A loop still in its pass may finish it, within the time the platform gives a stopping process.
                await asyncio.wait(tasks, timeout=Settings().stop_wait_s)

    app = FastAPI(title="kb-service", version="0.1.0", generate_unique_id_function=operation_id, lifespan=lifespan)
    install_error_handlers(app)

    @app.exception_handler(SourceGone)
    async def source_gone(_: Request, _e: SourceGone) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A source deleted while a request was changing it answers as one deleted before."""
        return JSONResponse(error_body(404, "not_found", "No source with that id."), status_code=404)

    install_auth(app, auth or Auth.from_settings(Settings(), audience="kb"))
    # The console calls this service from its own origin, so the browser preflights every request; without this
    # every knowledge page fails before the first byte, with no server-side error to see.
    cors_origins = Settings().cors_origins
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(cors_origins),
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Content-Type", "Accept", "Authorization", "X-API-Key", "X-Team-Id"],
            max_age=600,
        )
    service = KnowledgeService(
        KnowledgeStore(engine),
        files or file_intake(Settings()),
        HybridRetriever(engine, embedder),
        agents or agents_usage(Settings()),
        reader,
        people=people or platform_people(Settings()),
        readings=readings,
        ocr=Settings().kb_ocr,
        embedder=embedder,
        vectors=vectors,
        ai_clients=ai_clients,
        query_model=query_model,
        query_alias=Settings().kb_query_alias,
        search_wait_s=Settings().kb_search_wait_s,
        answer_wait_s=Settings().kb_answer_wait_s,
        rerank_wait_s=Settings().kb_rerank_wait_s,
        rerank_tie=Settings().kb_rerank_tie,
        scores_kept_days=Settings().kb_scores_kept_days,
        card_limits=Settings().kb_card,
    )
    errors = error_responses()

    @app.post(
        "/v1/events",
        name="receive",
        status_code=202,
        tags=["events"],
        response_model=Envelope[EventOut],
        responses=errors,
    )
    async def receive_event(caller: CurrentService, body: EventIn) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A service event: reading.finished and reading.failed from documents-service queue the job that indexes, or
        fails with the reason, the source items waiting on that file, and are answered at once. Service tokens with
        `events:emit` only, for the team the token names; the same event twice does the work once."""
        if "events:emit" not in caller.scopes:
            raise Forbidden("This service token does not hold the events:emit scope.", code="scope_required")
        if not caller.tenant_id or caller.team_id != body.team_id:
            raise Forbidden("A service event's workspace and team are the ones its token names.", code="team_mismatch")
        # Both ways: only agents-service reports answers, and it may send this service nothing else.
        if (caller.sub == "service:agents") != (body.name in questions.EVENTS):
            raise Forbidden("Only the agents service reports answers, and nothing else.", code="service_not_allowed")
        if body.name in questions.EVENTS:
            with isolation.scope(caller.tenant_id, body.team_id):
                written = await questions.receive(
                    service, Who(caller.tenant_id, "agents-service", body.team_id), body.name, body.key, body.payload
                )
            return ok({"name": body.name, "key": body.key, "status": "handled", "items": written, "queued": 0}, 202)
        queued, handled = 0, body.name in READING_EVENTS
        file_id = str(body.payload.get("fileId") or "")
        if handled and file_id:
            with isolation.scope(caller.tenant_id, body.team_id):
                queued = await service.queue_reading(
                    Who(caller.tenant_id, "documents-service", body.team_id),
                    file_id,
                    redescribed=_redescribed(body.payload),
                    event_key=body.key,
                )
        status = "handled" if handled else "unhandled"
        return ok({"name": body.name, "key": body.key, "status": status, "items": 0, "queued": queued}, 202)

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
        return Health(status="ok", units_not_embedded=backlog.pending)

    @app.get("/health/background", name="background", tags=["health"], response_model=BackgroundHealthOut)
    async def health_background() -> BackgroundHealthOut:  # pyright: ignore[reportUnusedFunction]
        """This service's background processes and their state; counts and error types only, no record's data."""
        return BackgroundHealthOut.model_validate(
            {
                "processes": background_report(
                    [*await LOCAL_BEATS.read(), *await heartbeats(engine).read()], "kb", time.time()
                )
            }
        )

    kbs = APIRouter(prefix="/v1/knowledge-bases", tags=["knowledge-bases"], responses=errors)

    @kbs.get(
        "/{kb_id}/unanswered",
        name="list_unanswered",
        response_model=Envelope[ListResult[questions.Question]],
        dependencies=SEARCHERS,
    )
    async def list_unanswered(  # noqa: PLR0917 - FastAPI reads each parameter from the signature  # pyright: ignore[reportUnusedFunction]
        kb_id: str,
        who: Caller,
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(alias="pageSize", ge=1)] = 25,
        search: str | None = None,
        status: Annotated[list[Literal["open", "solved", "discarded"]] | None, Query()] = None,
        kind: Annotated[list[Literal["unanswered", "reported"]] | None, Query()] = None,
        assignee: Annotated[list[str] | None, Query()] = None,
    ) -> JSONResponse:
        """The questions the base could not answer and the answers marked wrong, the latest asked first. Only the
        base's team reads them, and only with `knowledge.edit`; anyone else there answers 403."""
        filters = {"status": status, "kind": kind, "assignee": assignee}
        chosen = {k: list(v) for k, v in filters.items() if v}
        params = ListParams(page=page, page_size=page_size, search=search or None, filters=chosen)
        return ok(await questions.listed(service, who, kb_id, params))

    @kbs.get("", name="list", response_model=Envelope[ListResult[KnowledgeBaseRow]], dependencies=SEARCHERS)
    async def list_knowledge_bases(  # pyright: ignore[reportUnusedFunction]
        who: Caller,
        q: ListQuery,
        template_id: Annotated[list[str] | None, Query(alias="templateId")] = None,
        health: Annotated[list[Literal["healthy", "never", "degraded"]] | None, Query()] = None,
    ) -> JSONResponse:
        """The team's knowledge bases, newest first; `search` in the name, description or owner, `ids` for exact rows
        (pickers), `templateId` and `health` to filter; a facet by health. No `Tx`: "used by" is asked of
        agents-service after the page's transaction ends."""
        # Declared so the SDKs carry them; ListQuery reads the same keys as its filters, here and in the lists below.
        del template_id, health
        return ok(await service.list_bases(who, q))

    @kbs.get("/options", name="options", response_model=Envelope[OptionsPage], dependencies=SEARCHERS)
    async def knowledge_base_options(  # pyright: ignore[reportUnusedFunction]
        who: Person,
        _: Tx,
        search: str = "",
        cursor: str | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        ids: Annotated[list[str] | None, Query()] = None,
    ) -> JSONResponse:
        """Knowledge bases a picker offers, searched and limited in the query: the caller's team's and those no team
        owns. `ids` labels stored values instead of searching."""
        return ok(await service.base_options(who, search=search, cursor=cursor, limit=limit, ids=ids))

    @kbs.get("/refs", name="refs", response_model=Envelope[list[NamedRef]])
    async def knowledge_base_refs(caller: KnowledgeReader, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Knowledge bases by id and name, for agents-service's grant check and thread names, and for a person's picker
        or script: the tenant's for a service, the team's and unowned ones for a person."""
        return ok([{"id": b.id, "name": b.name} for b in await service.readable_bases(caller)])

    @kbs.post("/search", name="search", response_model=Envelope[SearchOut])
    async def search_knowledge(body: SearchIn, caller: KnowledgeReader) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Passages for an agent's turn (agents-service sends only the bases the agent is granted) or for a person, who
        searches only bases they may read."""
        found = await service.search(
            caller, body.kb_ids, body.question, limit=body.limit, asked=body, deadline_ms=body.deadline_ms
        )
        return ok(found)

    # A person's question only (AI Risk asks it as the person): a service token is refused 403 `scope_required`.
    @kbs.post("/answers", name="answer", response_model=Envelope[BasesAnswer], dependencies=[Depends(person)])
    async def answer_knowledge_bases(body: AnswersIn, caller: KnowledgeReader) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """One written answer from up to two bases, each citation naming its base: the first must be readable (404 as
        search answers otherwise); a further base the caller may not read is skipped and left out of `read`. A person
        asks; a service token is refused."""
        return ok(await service.answer_over(caller, body.kb_ids, body.question))

    @kbs.get("/{kb_id}", name="get", response_model=Envelope[KnowledgeBaseDetail], dependencies=SEARCHERS)
    async def get_knowledge_base(kb_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.get_base(who, kb_id))

    @kbs.post("", name="create", status_code=201, response_model=Envelope[KnowledgeBase])
    async def create_knowledge_base(body: KnowledgeBaseIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Makes a knowledge base in the acting team. 409 when the name or the `id` is already held, and 409
        `id_retired` when the `id` belonged to a base that was deleted: a deleted base's id is never issued again, so
        the caller makes the base under a new id."""
        return ok(await service.create_base(who, cast(BaseInput, body.model_dump(by_alias=True))), 201)

    @kbs.patch("/{kb_id}", name="update", response_model=Envelope[KnowledgeBase])
    async def update_knowledge_base(kb_id: str, body: KnowledgeBasePatch, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.update_base(who, kb_id, body.model_dump(exclude_none=True)))

    @kbs.post("/{kb_id}/sources", response_model=Envelope[KnowledgeBase])
    async def attach_sources(kb_id: str, body: AttachIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.attach(who, kb_id, body.source_ids))

    @kbs.get("/{kb_id}/documents", response_model=Envelope[DocumentList], dependencies=SEARCHERS)
    async def list_documents(  # pyright: ignore[reportUnusedFunction]
        kb_id: str,
        who: Person,
        *,
        page: Page = 1,
        page_size: PageSize = 25,
        search: str | None = None,
        feed: Annotated[list[Literal["uploaded", "synced"]] | None, Query()] = None,
        source_id: Annotated[list[str] | None, Query(alias="sourceId")] = None,
        status: Annotated[list[str] | None, Query()] = None,
        collection: Annotated[list[str] | None, Query()] = None,
        doc_type: Annotated[list[str] | None, Query(alias="docType")] = None,
        freshness: Annotated[list[str] | None, Query()] = None,
        sensitivity: Annotated[list[str] | None, Query()] = None,
        tags: Annotated[list[str] | None, Query()] = None,
        state: Annotated[list[str] | None, Query()] = None,
        owner: Annotated[list[str] | None, Query()] = None,
        empty: Annotated[list[Literal["true", "false"]] | None, Query()] = None,
        unowned: Annotated[list[Literal["true", "false"]] | None, Query()] = None,
        needs_check: Annotated[list[Literal["true", "false"]] | None, Query(alias="needsCheck")] = None,
        stale_reason: Annotated[list[str] | None, Query(alias="staleReason")] = None,
        unused: Annotated[list[Literal["true", "false"]] | None, Query()] = None,
        format: Literal["json", "csv"] = "json",
    ) -> Response:
        """A base's documents. Each filter keeps rows matching any of its values; each facet counts its values over
        the rows the other filters keep, so a chip's counts say what choosing it would show. Retired documents are
        listed only when `state` asks for them. `feed` keeps documents added by hand (`uploaded`: files and typed
        pages, which change only when added again) or fed by a website, an app or a push (`synced`). `format=csv`
        answers every row the filters keep, as a file."""
        # No `Tx`: the owners' names are asked of platform-service after the page's transaction ends.
        filters = {
            "feed": feed,
            "sourceId": source_id,
            "status": status,
            "collection": collection,
            "docType": doc_type,
            "freshness": freshness,
            "sensitivity": sensitivity,
            "tags": tags,
            "state": state,
            "owner": owner,
            "empty": empty,
            "unowned": unowned,
            "needsCheck": needs_check,
            "staleReason": stale_reason,
            "unused": unused,
        }
        chosen = {k: list(v) for k, v in filters.items() if v}
        q = ListParams(page=page, page_size=page_size, search=search or None, filters=chosen)
        if format == "csv":
            text = await cleanup.export_csv(service, who, kb_id, q)
            headers = {"Content-Disposition": 'attachment; filename="documents.csv"'}
            return Response(text, media_type="text/csv", headers=headers)
        return ok({**await service.documents(who, kb_id, q), "bulkMax": Settings().kb_bulk_max})

    @kbs.get("/{kb_id}/pages/lookup", name="page_lookup", response_model=Envelope[TitleLookup])
    async def page_lookup(  # pyright: ignore[reportUnusedFunction]
        kb_id: str, who: Person, _reader: KnowledgeReader, title: Annotated[str, Query(min_length=1, max_length=300)]
    ) -> JSONResponse:
        """Which page of the base a page written under this title would replace, and the base's other documents
        that carry the title. Asked before a page is saved; nothing is written."""
        return ok(await service.page_lookup(who, kb_id, title))

    @kbs.post(
        "/{kb_id}/pages",
        status_code=201,
        response_model=Envelope[Item],
        responses={202: {"model": Envelope[WrittenItem]}},
    )
    async def add_page(kb_id: str, body: PageIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A page as a document of the base. While a rebuild or sync holds the base's pages it answers 202 `queued`,
        with the run that will index it."""
        page = await service.add_page(who, kb_id, body.title, body.text)
        return ok(page, 202 if page.get("outcome") == "queued" else 201)

    @kbs.post(
        "/{kb_id}/documents",
        response_model=Envelope[AddedDocuments],
        responses={202: {"model": Envelope[AddedDocuments]}},
    )
    async def add_documents(kb_id: str, body: AddDocumentsIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Files already in Files, added to the base's documents source (made the first time) and synced at once.
        Answers once the sync ends, with its counts; a sync still going after 25 s answers 202, its run `queued`."""
        added = await service.add_documents(who, kb_id, body.file_ids, body.names, replace=body.replace)
        added["run"] = (await service.waited(who, [added["run"]]))[0]
        return ok(added, _sync_status([added["run"]]))

    @kbs.post("/{kb_id}/query", name="query", response_model=Envelope[PlaygroundAnswer], dependencies=SEARCHERS)
    async def query_knowledge_base(kb_id: str, body: QueryIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(
            await service.query(
                who,
                kb_id,
                body.question,
                asked=body,
                agent_limits=body.agent_limits,
                also=body.also_kb_ids or [],
                trial=body.trial,
            )
        )

    @kbs.delete("/{kb_id}/sources/{source_id}", response_model=Envelope[KnowledgeBase])
    async def detach_source(kb_id: str, source_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.detach(who, kb_id, source_id))

    @kbs.post(
        "/{kb_id}/refresh",
        name="refresh",
        response_model=RefreshRuns,
        responses={202: {"model": RefreshRuns}},
    )
    async def refresh_knowledge_base(kb_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Syncs every source of the base. Answers once all have ended, with their counts; one still going after 25 s
        makes the answer 202, its run `queued`. `skipped` lists each source that could not sync now, with the reason."""
        queued, skipped = await service.refresh(who, kb_id)
        runs = await service.waited(who, queued)
        return ok(runs, _sync_status(runs), beside={"skipped": [s.model_dump(by_alias=True) for s in skipped]})

    @kbs.post(
        "/{kb_id}/retry-failed",
        response_model=RefreshRuns,
        responses={202: {"model": RefreshRuns}},
    )
    async def retry_failed(kb_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Reads the base's failed documents again. Answers as Refresh does."""
        queued, skipped = await service.refresh(who, kb_id, retry=True)
        runs = await service.waited(who, queued)
        return ok(runs, _sync_status(runs), beside={"skipped": [s.model_dump(by_alias=True) for s in skipped]})

    @kbs.delete("/{kb_id}", name="remove", status_code=204, response_class=Response)
    async def remove_knowledge_base(kb_id: str, who: Caller) -> Response:  # pyright: ignore[reportUnusedFunction]
        await service.remove_base(who, kb_id)
        return Response(status_code=204)

    sources = APIRouter(prefix="/v1/sources", tags=["sources"], responses=errors)

    @sources.get("", name="list", response_model=Envelope[ListResult[SourceRow]], dependencies=SEARCHERS)
    async def list_sources(  # pyright: ignore[reportUnusedFunction]
        who: Person,
        _: Tx,
        q: ListQuery,
        *,
        not_in_kb: Annotated[str | None, Query(alias="notInKb", min_length=1, max_length=64)] = None,
        source_type: Annotated[list[str] | None, Query(alias="type")] = None,
        status: Annotated[list[str] | None, Query()] = None,
    ) -> JSONResponse:
        """The team's sources, newest first; `search` in the name, owner or collection; filters and facets by type and
        status. `notInKb` leaves out the sources that knowledge base already reads, with the total and the facets
        counted over what is left; a base the caller may not read answers 404."""
        del source_type, status
        return ok(await service.list_sources(who, q, not_in_kb=not_in_kb))

    @sources.get(
        "/from-plugin", name="list_plugin", response_model=Envelope[list[PluginSource]], dependencies=SEARCHERS
    )
    async def list_plugin_sources(  # pyright: ignore[reportUnusedFunction]
        who: Caller, _: Tx, plugin: Annotated[str, Query(min_length=1, max_length=200)]
    ) -> JSONResponse:
        """The sources the team made from a plugin's knowledge sources, for the app's resource list in tools-service:
        each with the plugin's source name and the bases it feeds."""
        return ok(await service.plugin_sources(who, plugin))

    @sources.get("/{source_id}", name="get", response_model=Envelope[SourceDetail], dependencies=SEARCHERS)
    async def get_source(source_id: str, who: Person, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.get_source(who, source_id))

    @sources.post("", name="create", status_code=201, response_model=Envelope[CreatedSource])
    async def create_source(body: SourceIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.create_source(who, cast(SourceInput, body.model_dump(by_alias=True))), 201)

    @sources.post("/preview", name="preview", response_model=Envelope[SourcePreview])
    async def preview_source(body: PreviewIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """What a plugin source with these settings would take in (a site's pages, each with its outcome), asked of
        the plugin's preview tool. Nothing is stored."""
        return ok((await service.preview_source(who, body)).model_dump(by_alias=True))

    @sources.post("/scopes", name="scopes", response_model=Envelope[ScopesPage])
    async def source_scopes(body: ScopesIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """What a plugin source can be pointed at, for Add source's pickers: its plugin's scopes tool searched by name
        (sites, spaces), or what one picked site holds (`parent`). Nothing is stored."""
        return ok((await service.source_scopes(who, body)).model_dump(by_alias=True, exclude_none=True))

    @sources.get("/{source_id}/tombstones", response_model=Envelope[list[Tombstone]], dependencies=SEARCHERS)
    async def list_tombstones(source_id: str, who: Person, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Addresses removed after answering gone twice at their source; a sync leaves them out until lifted."""
        return ok([t.model_dump(by_alias=True) for t in await service.tombstones(who, source_id)])

    @sources.post("/{source_id}/tombstones/lift", response_model=Envelope[list[Tombstone]])
    async def lift_tombstones(source_id: str, body: TombstonesIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok([t.model_dump(by_alias=True) for t in await service.lift_tombstones(who, source_id, body.ids)])

    @sources.post("/{source_id}/ai-approval", response_model=Envelope[Source])
    async def decide_ai_steps(source_id: str, body: AiApprovalIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The knowledge owner approves the source's AI steps (likely questions) as now chosen, or takes the approval
        back; the change goes to the audit log, and approving rebuilds the pieces in the background."""
        return ok(await service.decide_ai_steps(who, source_id, approve=body.decision == "approve"))

    @sources.get("/{source_id}/ai-estimate", response_model=Envelope[AiEstimate], dependencies=SEARCHERS)
    async def estimate_ai_steps(source_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """What the source's chosen AI steps would cost, from a split of up to 20 of its items with no model called:
        calls and tokens for the sample and the whole source, with the basis."""
        return ok(await service.estimate_ai_steps(who, source_id))

    @sources.post("/{source_id}/preview-split", response_model=Envelope[SplitPreview])
    async def preview_split(source_id: str, body: PreviewSplitIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """One of the source's documents split as the source is saved and as it would be with these cleaning and split
        settings saved, with what cleaning would remove and why. Nothing is stored, and no model is called unless
        `aiCleaning` asks for AI cleaning on this document."""
        given = body.model_dump(include={"cleaning", "ingest"}, exclude_none=True)
        return ok(
            await service.preview_split(
                who, source_id, body.item_id, given, page=body.page, ai_cleaning=body.ai_cleaning
            )
        )

    @sources.post("/{source_id}/files", response_model=Envelope[list[AddedFile]])
    async def add_files(source_id: str, body: FileIdsIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Files already in Files, by id: each must be the team's and scanned clean, and is referenced there so it is
        kept while the source reads it. The next sync indexes them."""
        return ok(await service.add_files(who, source_id, body.file_ids, body.names, replace=body.replace))

    @sources.post(
        "/{source_id}/sync",
        name="sync",
        response_model=Envelope[SyncRun],
        responses={202: {"model": Envelope[SyncRun]}},
    )
    async def sync_source(
        source_id: str, who: Caller, body: Annotated[SyncIn, Body(default_factory=SyncIn)]
    ) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Sync now. Answers once the sync ends, with its counts; a sync still going after 25 s answers 202, its run
        `queued`, to read by id."""
        run = (await service.waited(who, [await service.sync(who, source_id, full=body.full, retry=body.retry)]))[0]
        return ok(run, _sync_status([run]))

    @sources.get("/{source_id}/runs", response_model=Envelope[ListResult[SyncRun]], dependencies=SEARCHERS)
    async def list_runs(  # pyright: ignore[reportUnusedFunction]
        source_id: str,
        who: Person,
        _: Tx,
        q: ListQuery,
        status: Annotated[list[str] | None, Query()] = None,
    ) -> JSONResponse:
        """A source's sync runs, newest first, with a filter and a facet by status."""
        del status
        return ok(await service.source_runs(who, source_id, q))

    @sources.patch("/{source_id}", name="update", response_model=Envelope[Source])
    async def update_source(source_id: str, body: SourcePatch, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(
            await service.update_source(
                who, source_id, cast(SourcePatchInput, body.model_dump(exclude_none=True, by_alias=True))
            )
        )

    @sources.post("/{source_id}/pause", name="pause", response_model=Envelope[Source])
    async def pause_source(source_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.set_paused(who, source_id, paused=True))

    @sources.post("/{source_id}/resume", name="resume", response_model=Envelope[Source])
    async def resume_source(source_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.set_paused(who, source_id, paused=False))

    @sources.post(
        "/{source_id}/items",
        response_model=Envelope[WrittenItem],
        responses={202: {"model": Envelope[WrittenItem]}},
    )
    async def put_item(source_id: str, body: WrittenItemIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Writes one item into a typed text or push source by its name, kept as a file and indexed at once. Sending
        the same name and content again changes nothing and starts no sync; new content is the item's next version.
        While a rebuild or sync holds the source it answers 202 `queued`, with the run that will index it."""
        written = await service.put_item(who, source_id, cast(ItemInput, body.model_dump(exclude_none=True)))
        return ok(written, 202 if written["outcome"] == "queued" else 200)

    @sources.get("/{source_id}/items/lookup", name="item_lookup", response_model=Envelope[TitleLookup])
    async def item_lookup(  # pyright: ignore[reportUnusedFunction]
        source_id: str,
        who: Person,
        _reader: KnowledgeReader,
        title: Annotated[str, Query(min_length=1, max_length=300)],
    ) -> JSONResponse:
        """Which item of the source a page written under this title would replace, and the source's other items
        that carry the title. Nothing is written."""
        return ok(await service.item_lookup(who, source_id, title))

    @sources.get("/{source_id}/items", response_model=Envelope[ListResult[Item]], dependencies=SEARCHERS)
    async def list_items(  # pyright: ignore[reportUnusedFunction]
        source_id: str, who: Person, q: ListQuery, status: Annotated[list[str] | None, Query()] = None
    ) -> JSONResponse:
        """A source's documents, oldest first; `search` in the title or path; a filter and a facet by status."""
        del status
        # No `Tx`: the owners' names are asked of platform-service after the page's transaction ends.
        return ok(await service.source_items(who, source_id, q))

    @sources.delete("/{source_id}", name="remove", status_code=204, response_class=Response)
    async def remove_source(source_id: str, who: Caller) -> Response:  # pyright: ignore[reportUnusedFunction]
        await service.remove_source(who, source_id)
        return Response(status_code=204)

    items = APIRouter(prefix="/v1/items", tags=["items"], responses=errors)

    @items.post("/{item_id}/verify", name="verify", response_model=Envelope[Item])
    async def verify_item(item_id: str, body: VerifyIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.verify_item(who, item_id, verified=body.verified, until=body.until))

    @items.patch("/{item_id}/review-by", name="set_review_by", response_model=Envelope[Item])
    async def set_review_by(item_id: str, body: ReviewByIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.set_review_by(who, item_id, body.review_due))

    @items.put("/{item_id}/outdated", name="mark_outdated", response_model=Envelope[Item])
    async def mark_outdated(item_id: str, body: OutdatedIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Marks the document outdated: every search and answer leaves it out until the mark is cleared."""
        return ok(await service.set_outdated(who, item_id, note=body.note))

    @items.delete("/{item_id}/outdated", name="clear_outdated", response_model=Envelope[Item])
    async def clear_outdated(item_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.set_outdated(who, item_id, note=None))

    @items.put("/{item_id}/retired", name="retire", response_model=Envelope[Item])
    async def retire_item(
        item_id: str, who: Caller, body: Annotated[RetireIn, Body(default_factory=RetireIn)]
    ) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Retires the document: out of every search, answer and the default list until it is restored."""
        return ok(await cleanup.retire(service, who, item_id, reason=body.reason))

    @items.delete("/{item_id}/retired", name="restore", response_model=Envelope[Item])
    async def restore_item(item_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await cleanup.restore(service, who, item_id))

    @items.post("/bulk", name="bulk", response_model=Envelope[BulkOut])
    async def bulk_items(body: BulkIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """One action on many documents, each checked as its single route checks it, with a result per id."""
        done = await cleanup.bulk(
            service, who, body.ids, body.action, until=body.until, owner=body.owner, review_due=body.review_due
        )
        return ok(done)

    @items.post("/{item_id}/flags", name="flag", response_model=Envelope[ItemFlag])
    async def flag_item(item_id: str, body: FlagIn, who: Person) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Says the document is wrong or asks for a check; its owner sees it listed and it stays in answers."""
        return ok(await service.flag_item(who, item_id, kind=body.kind, note=body.note))

    unanswered = APIRouter(prefix="/v1/knowledge-unanswered", tags=["knowledge-bases"], responses=errors)

    @unanswered.patch("/{question_id}", name="change", response_model=Envelope[questions.Question])
    async def change_question(question_id: str, body: questions.QuestionIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Assigns a question, marks it solved (naming the fixed document) or discards it."""
        return ok((await questions.change(service, who, question_id, body)).model_dump(mode="json"))

    flags = APIRouter(prefix="/v1/knowledge-flags", tags=["items"], responses=errors)

    @flags.patch("/{flag_id}", name="settle_flag", response_model=Envelope[ItemFlag])
    async def settle_flag(flag_id: str, body: FlagStatusIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.settle_flag(who, flag_id, status=body.status))

    @items.delete("/{item_id}", name="delete", status_code=204, response_class=Response)
    async def delete_item(item_id: str, who: Caller) -> Response:  # pyright: ignore[reportUnusedFunction]
        """Takes the document out of every base its source feeds. A file leaves the source; a page or record a tool
        source lists is tombstoned, so a sync skips it until the tombstone is lifted."""
        await service.delete_item(who, item_id)
        return Response(status_code=204)

    @items.put("/{item_id}/owner", name="set_owner", response_model=Envelope[Item])
    async def set_item_owner(item_id: str, body: OwnerIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.set_item_owner(who, item_id, body.owner))

    @items.get(
        "/{item_id}/chunks", name="list_chunks", response_model=Envelope[ListResult[ItemChunk]], dependencies=SEARCHERS
    )
    async def list_item_chunks(item_id: str, who: Caller, q: ListQuery) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A page of the document's pieces in reading order; `search` matches a piece's text and section."""
        return ok(await service.item_chunks(who, item_id, q))

    @items.get("/{item_id}/text", name="get_text", response_model=Envelope[ItemText], dependencies=SEARCHERS)
    async def get_item_text(  # pyright: ignore[reportUnusedFunction]
        item_id: str, who: Caller, page: int | None = Query(None, ge=1), removed: bool = Query(False)
    ) -> JSONResponse:
        """What was read from one page of the document's file (the first unless `page` is given; past the last page,
        the last), section by section, each paragraph with its lines' places on the page, with every page's summary
        and why any page was not read: the text beside the original in the document view. `removed` shows what
        cleaning removed too, each part in its place with its rule."""
        return ok(await service.item_text(who, item_id, page=page, removed=removed))

    @items.get("/{item_id}/card", name="get_card", response_model=Envelope[ItemCard], dependencies=SEARCHERS)
    async def get_item_card(item_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """What the document is, its author and date, a summary and the claims it makes, each tied to its piece; or why
        it has no card (the source's AI steps are not approved, the document failed, none written yet)."""
        return ok(await service.item_card(who, item_id))

    @items.get("/{item_id}", name="get", response_model=Envelope[ItemWithDetail], dependencies=SEARCHERS)
    async def get_item(item_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.item(who, item_id))

    changes = APIRouter(prefix="/v1/knowledge-changes", tags=["changes"], responses=errors)

    @changes.get("", name="list", response_model=Envelope[ChangeList], dependencies=SEARCHERS)
    async def list_changes(  # pyright: ignore[reportUnusedFunction]
        who: Person,
        _: Tx,
        *,
        page: Page = 1,
        page_size: PageSize = 25,
        search: str | None = None,
        view: str = "resolved",
        kb_id: Annotated[str | None, Query(alias="kbId")] = None,
        origin: Annotated[list[str] | None, Query(max_length=4)] = None,
    ) -> JSONResponse:
        """The Changes queue: `view` open, mine, resolved or all; `origin` (source_sync, generated_faq) filters on the
        server, and the origin facet counts the view before that filter."""
        found = await service.list_changes(
            who, view=view, kb_id=kb_id, page=page, page_size=page_size, search=search, origin=origin
        )
        return ok(found)

    @changes.post("/decide", name="decide", response_model=Envelope[list[KnowledgeChange]])
    async def decide_changes(body: DecideIn, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Approves or rejects FAQ drafts and held versions, one or many; an approved pair is searchable at once and
        cites its passage. Each change is decided by itself: when some are refused the others stay decided, and the 409
        names both in `details` (`decided`: ids; `refused`: id, code and message). A change already decided the same way
        counts as decided; one whose document changed since is refused with `document_changed`."""
        return ok(await service.decide_drafts(who, body.ids, decision=body.decision, reason=body.reason))

    @changes.patch("/{change_id}", name="edit", response_model=Envelope[KnowledgeChange])
    async def edit_change(change_id: str, body: DraftEdit, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Edits an FAQ draft's question and answer; it still waits for review. The quote stays the source's."""
        [edited] = await service.decide_drafts(who, [change_id], decision="edit", edit=body.model_dump())
        return ok(edited)

    @changes.get("/{change_id}", name="get", response_model=Envelope[KnowledgeChange], dependencies=SEARCHERS)
    async def get_change(change_id: str, who: Person, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.get_change(who, change_id))

    runs = APIRouter(prefix="/v1/sync-runs", tags=["sources"], responses=errors)

    @runs.get("/{run_id}", response_model=Envelope[SyncRun], dependencies=SEARCHERS)
    async def get_run(run_id: str, who: Person, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.get_run(who, run_id))

    @runs.post("/{run_id}/cancel", response_model=Envelope[SyncRun])
    async def cancel_run(run_id: str, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Ends a queued run, or stops a running sync or rebuild after the item in hand, keeping what it indexed. 409
        `run_not_running` when it has ended."""
        return ok(await service.cancel_run(who, run_id))

    @app.get(
        "/v1/knowledge/source-kinds",
        name="kinds",
        tags=["sources"],
        response_model=Envelope[list[SourceKind]],
        responses=errors,
        dependencies=SEARCHERS,
    )
    async def source_kinds(who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """What a team can add as a source: the built-in kinds, then each knowledge source of the team's apps that are
        on, with whether it is connected and what it asks for. Add source lists exactly these."""
        return ok(await service.source_kinds(who))

    @app.get(
        "/v1/knowledge/lookups",
        tags=["knowledge-bases"],
        response_model=Envelope[Lookups],
        responses=errors,
        dependencies=SEARCHERS,
    )
    async def lookups(who: Person, _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return ok(await service.lookups(who))

    app.include_router(jobs_router(service, person=person, who=who, knowledge_reader=knowledge_reader))
    app.include_router(runs)
    app.include_router(changes)
    app.include_router(kbs)
    app.include_router(items)
    app.include_router(flags)
    app.include_router(unanswered)
    app.include_router(sources)
    return app
