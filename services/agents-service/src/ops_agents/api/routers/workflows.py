"""/v1/workflows: the console's workflows contract (apps/console/src/lib/api/contract.ts, `workflows`) over the
workflow registry. Rows are the console's `Workflow`; a detail adds the live graph and the draft. Bulk routes are not
served. A workflow's id is its graph name: `POST /v1/threads {graph: <id>}` starts it on its pointer.

A route that only reads and writes this service's database answers in one request transaction (`Tx`). Three take
none, so no connection is held while another party answers: the read names its team from platform-service, the
publish request reads the team's publish policy and review deadline there, and the test run runs the model."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, NotRequired, TypeAlias, TypedDict

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pydantic import BaseModel, Field

from ops_access import can
from ops_agents.graphs.definition import ROUTE_OP_LABELS, compile_definition, route_field_types
from ops_engine.store.definitions import HUMAN_REVIEW
from ops_identity import CurrentTenantCaller
from ops_identity.fastapi import Tx
from ops_service_kit.errors import Conflict, NotFound, ServiceUnavailable, Unprocessable, ValidationFailed
from ops_service_kit.http import Envelope, In, Json, JsonList, ListResult, pagination
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.listing import IDS_MAX, ListParams
from ops_service_kit.names import Name
from ops_service_kit.narrow import json_object
from ops_store import isolation
from ops_store.listing import ListPage

from ...store.tenancy import tenant_tx
from ...store.workflow_list import SORTS, PageExtra, WorkflowRow, page_details, workflows_page
from ...store.workflow_registry import (
    CheckResultJSON,
    NewValidation,
    RegistryWorkflowRow,
    ValidationRow,
    ValidationSummaryJSON,
)
from .. import engine_lifecycle
from ..agent_registry import registry as agent_registry
from ..agent_registry import review_view
from ..auth import Principal, person_email, principal, reader_of, require_builder
from ..deps import Runtime, runtime
from ..envelope import ok
from ..publish_policy import decide
from ..review_sla import sla_hours
from ..rights import rights
from ..run_person import asked_by
from ..schemas import (
    PublishReview,
    RouteVocabulary,
    ValidationRun,
    Version,
    Workflow,
    WorkflowDetail,
    WorkflowDraft,
    WorkflowRef,
    WorkflowRun,
    WorkflowTestRun,
)
from ..team_names import team_name
from ..workflow_registry import (
    WorkflowJSON,
    WorkflowLeadJSON,
    WorkflowRunJSON,
    WorkflowStartJSON,
    agent_pins,
    compile_graph,
    counts_24h,
    new_row,
    pending_json,
    publish,
    registry,
    run_rows,
    template_graph,
    workflow_view,
)
from . import engine

router = APIRouter(prefix="/v1/workflows", dependencies=[Depends(principal)])
# For other services (tools-service's approvals): an Ed25519 service token for audience "agents" naming the tenant.
refs_router = APIRouter(prefix="/v1/workflow-refs")
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040
# Every GET here asks the acting team's workflows view cell, as the engine routes do (engine.Reader).
Reader: TypeAlias = Annotated[Principal, Depends(reader_of("workflows"))]  # noqa: UP040

# A test run answers each pause with an approval; a graph that pauses more often than this is looping.
MAX_TEST_PAUSES = 5


class WorkflowInput(In):
    name: Name
    trigger: str = "Manual"
    template: Literal["blank", "approval", "triage", "chat"] = "blank"
    agent_slug: str | None = None


class GraphBody(In):
    graph: dict[str, Any]


class ValidateInput(In):
    graph: dict[str, Any]
    target: Literal["draft", "live"] = "draft"


class PublishInput(In):
    graph: dict[str, Any]
    note: str = ""
    validation_run_id: str | None = None
    checks_failing: int = 0


class SettingsInput(In):
    name: Name | None = None
    description: str | None = None
    trigger: str | None = None


class StatusInput(In):
    status: Literal["live", "draft", "paused"]


class PointerInput(In):
    version: int


class TestInput(In):
    """The sample case: the email a definition's nodes read (`WorkflowState.email`)."""

    email: dict[str, Any] = Field(
        default_factory=lambda: {
            "sender": "test@example.com",
            "subject": "Test",
            "body": "A test case.",
            "attachments": [],
        }
    )
    graph: dict[str, Any] | None = None


async def _view(
    rt: Runtime, workflow_id: str, counts: tuple[dict[str, int], dict[str, int]] | None = None
) -> WorkflowJSON:
    reg = registry(rt)
    row = await reg.row(workflow_id)
    versions = await reg.versions(workflow_id)
    live = next((v for v in versions if v.version == row.published_version), None)
    pending = next(
        (r for r in await agent_registry(rt).requests("workflow", workflow_id) if r.status == "pending"), None
    )
    runs, waiting = counts or await counts_24h(rt)
    return workflow_view(
        row,
        version=row.published_version,
        live_graph=live.graph if live else None,
        draft=row.draft,
        pending=pending,
        runs=runs.get(workflow_id, 0),
        waiting=waiting.get(workflow_id, 0),
    )


class DraftJSON(TypedDict):
    """`schemas.WorkflowDraft` as a detail shows it, in reply order."""

    graph: Json
    savedAt: str | None
    savedBy: str | None


class WorkflowDetailJSON(WorkflowJSON):
    """`schemas.WorkflowDetail` before the team's name and the caller's rights, in reply order."""

    graph: Json
    draft: NotRequired[DraftJSON]


async def _detail(rt: Runtime, workflow_id: str) -> WorkflowDetailJSON:
    reg = registry(rt)
    row = await reg.row(workflow_id)
    versions = await reg.versions(workflow_id)
    live = next((v for v in versions if v.version == row.published_version), None)
    graph: Json = (live.graph if live else row.draft) or {"nodes": [], "edges": []}
    out: WorkflowDetailJSON = {**await _view(rt, workflow_id), "graph": {"workflowId": workflow_id, **graph}}
    if row.draft is not None:
        out["draft"] = {
            "graph": {"workflowId": workflow_id, **row.draft},
            "savedAt": row.draft_saved_at,
            "savedBy": row.draft_saved_by,
        }
    return out


def _graph(raw: Json) -> Json:
    """The nodes and edges of a console graph; the console's workflowId and emailConfig are not part of it."""
    return {"nodes": raw.get("nodes") or [], "edges": raw.get("edges") or []}


V1_START: WorkflowStartJSON = {"kind": "form", "byHand": True, "takesFiles": False}


class WorkflowsQuery(BaseModel):
    page: int = Field(default=1, ge=1)
    pageSize: int = Field(default=25, ge=1, le=200)  # noqa: N815 - the console's query parameter
    search: str | None = None
    sortBy: str | None = None  # noqa: N815
    sortOrder: Literal["asc", "desc"] = "asc"  # noqa: N815
    status: list[str] = Field(default_factory=list[str])
    # What Start run offers: the workflows a person starts by hand.
    startable: bool = False
    # What Files offers to start with a file: those whose start form takes one.
    takesFiles: bool = False  # noqa: N815
    engine: Literal["all", "current"] = "all"
    # Exact rows by id, whatever the search says: a picker labelling the workflow a form or trigger holds.
    ids: list[str] | None = Field(default=None, max_length=IDS_MAX)


@router.get("", name="list", tags=["workflows"], response_model=Envelope[ListResult[Workflow]])
async def list_workflows(rt: Rt, me: Reader, _: Tx, q: Annotated[WorkflowsQuery, Query()]) -> JSONResponse:
    """The team's workflows of both engines, a page at a time, from one statement over both (store.workflow_list).
    `startable` keeps those a person starts by hand (Start run), `takesFiles` those whose start form takes a file
    (Files' "Start a workflow with this file"); each row's `start` says how it starts. `engine=current` leaves out the
    earlier engine's workflows, since the console no longer shows them. Sorted by the sort column (name unless one of
    SORTS), then by engine and id; a page past the end answers the last page."""
    since = (datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    params = ListParams(
        page=q.page,
        search=q.search,
        sort_by=q.sortBy if q.sortBy in SORTS else "name",
        sort_order=q.sortOrder,
        ids=q.ids or None,
        filters={"status": q.status} if q.status else {},
    )
    # This route's own page size (WorkflowsQuery, up to 200): the console's pickers read 100 and 200 at a time.
    params = params.model_copy(update={"page_size": q.pageSize})
    async with tenant_tx(rt.db) as c:
        listed = await workflows_page(
            c,
            params,
            since=since,
            current_only=q.engine == "current",
            startable=q.startable,
            takes_files=q.takesFiles,
        )
        rows = listed["data"]
        details = await page_details(
            c,
            [str(r["id"]) for r in rows if r["source"] == "v1"],
            [str(r["id"]) for r in rows if r["source"] == "v2"],
            since=since,
        )
    data = [_listed_row(row, details[row.source, row.id]) for row in map(WorkflowRow.model_validate, rows)]
    return ok({**listed, "data": data})


def _listed_row(r: WorkflowRow, more: PageExtra) -> WorkflowJSON:
    """A page row as schemas.Workflow: a v1 workflow as its detail page shows it, a v2 one with its steps and gates
    from its latest definition and the fields v2 has no counterpart for (agents, deployments) empty."""
    pending = more.pending
    if r.source == "v1":
        return {
            **workflow_view(
                r,
                version=r.version,
                live_graph=more.graph,
                draft=more.draft,
                pending=pending,
                runs=r.runs24h,
                waiting=more.waiting,
            ),
            "start": V1_START,
        }
    stored = more.definition if isinstance(more.definition, dict) else {}
    raw = stored.get("nodes")
    nodes = [n for n in raw if isinstance(n, dict)] if isinstance(raw, list) else []
    lead: WorkflowLeadJSON = {
        "id": r.id,
        "name": r.name,
        "description": r.description,
        "teamId": r.team_id,
        "trigger": r.trigger,
        "agentSlugs": [],
        "stepCount": len(nodes),
        "gateCount": sum(1 for n in nodes if n.get("type") == HUMAN_REVIEW),
        "runs24h": r.runs24h,
        "reviewed24h": more.reviewed,
        "openReviews": more.open_reviews,
        "status": r.status,
        "version": r.version,
        "updatedAt": r.updated_at,
    }
    start: WorkflowStartJSON = {
        "kind": engine.start_of(stored)["kind"],
        "byHand": r.startable,
        "takesFiles": r.takes_files,
    }
    row: WorkflowJSON = {**lead, "deploymentCount": 0, "kind": "standard", "engine": "v2", "start": start}
    if pending:
        row["pendingPublish"] = pending_json(pending)
    return row


async def changeable(rt: Runtime, me: Principal, workflow_id: str, action: str) -> RegistryWorkflowRow:
    """The workflow's row once the caller may change it (auth.require_builder: the roles grid, in the team that owns
    it or, for one no team owns, the team the request acts in)."""
    row = await registry(rt).row(workflow_id)
    require_builder(
        me,
        area="workflows",
        team_id=row.team_id,
        action=action,
        what=f"workflow {row.name}",
    )
    return row


@router.post("", name="create", tags=["workflows"], response_model=Envelope[Workflow], status_code=201)
async def create_workflow(rt: Rt, me: Me, _: Tx, body: WorkflowInput) -> JSONResponse:
    """Creates the row with the template's graph as its draft. The id is a new graph name."""
    require_builder(me, area="workflows", team_id=me.team_id, action="create", what="a workflow")
    if body.template == "chat" and not body.agent_slug:
        raise ValidationFailed("The chat template needs agentSlug.", code="agent_required")
    wid = new_id("wf")
    draft = template_graph(body.template, body.trigger, body.agent_slug)
    await registry(rt).create(new_row(wid, body.name, body.trigger, team_id=me.team_id, draft=draft, by=me.email))
    return ok(await _view(rt, wid), status=201)


@router.get("/route-fields", response_model=Envelope[RouteVocabulary])
async def route_fields(_: Reader) -> JSONResponse:
    """What a branch's route may compare (`data.routes`): the fields with their types, and the operators with the
    types each applies to. The same lists the definition's validation enforces."""
    fields = [{"name": n, "type": t} for n, t in route_field_types().items()]
    ops = [
        {"op": op, "label": label, "types": list(types), **({"list": True} if op == "in" else {})}
        for op, (label, types) in ROUTE_OP_LABELS.items()
    ]
    return ok({"fields": fields, "ops": ops})


@router.get("/{workflow_id}", name="get", tags=["workflows"], response_model=Envelope[WorkflowDetail])
async def get_workflow(rt: Rt, me: Reader, workflow_id: str) -> JSONResponse:
    async with isolation.request_transaction():
        detail = await _detail(rt, workflow_id)
        rights_of = await rights(lambda action: changeable(rt, me, workflow_id, action))
    # platform-service names the team with nothing open.
    return ok({**detail, **await team_name(rt, detail.get("teamId")), **rights_of})


@router.patch("/{workflow_id}", response_model=Envelope[Workflow])
async def update_settings(rt: Rt, me: Me, _: Tx, workflow_id: str, body: SettingsInput) -> JSONResponse:
    await changeable(rt, me, workflow_id, "edit")
    values = body.model_dump(exclude_none=True)
    if values:
        await registry(rt).update(workflow_id, **values)
    return ok(await _view(rt, workflow_id))


@router.delete("/{workflow_id}", name="delete", tags=["workflows"], status_code=204, response_model=None)
async def delete_workflow(rt: Rt, me: Me, _: Tx, workflow_id: str) -> Response:
    """Marks the row deleted: it leaves the list and new threads refuse the id; threads already running keep going."""
    row = await changeable(rt, me, workflow_id, "delete")
    await agent_registry(rt).withdraw_for_delete(
        "workflow", workflow_id, team=row.team_id or "", name=row.name, by=me.actor
    )
    await registry(rt).delete(workflow_id)
    return Response(status_code=204)


@router.put("/{workflow_id}/draft", response_model=Envelope[WorkflowDraft])
async def save_draft(rt: Rt, me: Me, _: Tx, workflow_id: str, body: GraphBody) -> JSONResponse:
    await changeable(rt, me, workflow_id, "save")
    at = now_iso()
    await registry(rt).update(workflow_id, draft=_graph(body.graph), draft_saved_at=at, draft_saved_by=me.email)
    return ok({"graph": {"workflowId": workflow_id, **_graph(body.graph)}, "savedAt": at, "savedBy": me.email})


@router.delete("/{workflow_id}/draft", response_model=Envelope[None])
async def discard_draft(rt: Rt, me: Me, _: Tx, workflow_id: str) -> JSONResponse:
    await changeable(rt, me, workflow_id, "discard the draft of")
    await registry(rt).update(workflow_id, draft=None, draft_saved_at=None, draft_saved_by=None)
    return ok(None)


@router.post("/{workflow_id}/validate", response_model=Envelope[ValidationRun])
async def validate_graph(rt: Rt, me: Me, _: Tx, workflow_id: str, body: ValidateInput) -> JSONResponse:
    """Compiles the graph and records each check as a result: the node catalogue, agent pins (each agent step must
    name a published agent), one trigger, reachability, and the definition's own validation. Advisory: it blocks
    nothing; a publish compiles again."""
    await changeable(rt, me, workflow_id, "validate")
    compiled = compile_graph(workflow_id, _graph(body.graph), await agent_pins(rt))
    results = [c.result() for c in compiled.checks]
    passed = sum(1 for c in compiled.checks if c.passed)
    run: NewValidation = {
        "id": new_id("val"),
        "workflow_id": workflow_id,
        "ran_at": now_iso(),
        "target": body.target,
        "results": results,
        "summary": {"passed": passed, "total": len(results), "regressions": 0, "checksFailing": compiled.failing},
    }
    await registry(rt).save_validation(run)
    return ok(_validation_view(run))


class ValidationRunJSON(TypedDict):
    """`schemas.ValidationRun`, in reply order: a run as recorded now, or as read back."""

    id: str
    workflowId: str
    ranAt: str
    target: str
    results: list[CheckResultJSON] | JsonList
    summary: ValidationSummaryJSON | Json


def _validation_view(run: NewValidation | ValidationRow) -> ValidationRunJSON:
    if isinstance(run, ValidationRow):
        return {
            "id": run.id,
            "workflowId": run.workflow_id,
            "ranAt": run.ran_at,
            "target": run.target,
            "results": run.results,
            "summary": run.summary,
        }
    return {
        "id": run["id"],
        "workflowId": run["workflow_id"],
        "ranAt": run["ran_at"],
        "target": run["target"],
        "results": run["results"],
        "summary": run["summary"],
    }


@router.get("/{workflow_id}/validations/latest", response_model=Envelope[ValidationRun | None])
async def last_validation(rt: Rt, _: Tx, __: Reader, workflow_id: str) -> JSONResponse:
    await registry(rt).row(workflow_id)
    run = await registry(rt).last_validation(workflow_id)
    return ok(_validation_view(run) if run else None)


async def _failed_step(graph_run: Any, config: Any) -> Json | None:
    """The newest tool step of a test run that failed, from the run's saved states. The state's `tool_error` is what
    the outcome route reads, so a later step that works clears it; the test still names the step that failed."""
    async for saved in graph_run.aget_state_history(config):
        failure = saved.values.get("tool_error")
        if failure:
            return json_object(failure)
    return None


@router.post("/{workflow_id}/test", response_model=Envelope[WorkflowTestRun])
async def test_run(rt: Rt, me: Me, workflow_id: str, body: TestInput) -> JSONResponse:
    """Runs the draft (or the given graph) once on the sample email, in memory: no thread is kept, and each pause is
    answered with an approval so the run goes to its end."""
    if rt.graph_deps is None:
        raise ServiceUnavailable(rt.model_error or "No model is configured.", code="model_unavailable")
    row = await changeable(rt, me, workflow_id, "test")
    graph = _graph(body.graph or row.draft or {})
    compiled = compile_graph(workflow_id, graph, await agent_pins(rt))
    if compiled.definition is None:
        raise Unprocessable(
            "The graph does not compile.",
            code="checks_failing",
            details={"checks": [c.result() for c in compiled.checks if not c.passed]},
        )
    graph_run: Any = compile_definition(compiled.definition, rt.graph_deps, InMemorySaver())
    config: Any = {"configurable": {"thread_id": new_id("wft")}}
    pauses = 0
    with asked_by(person_email(me)):
        values = await graph_run.ainvoke({"email": body.email}, config)
        while (await graph_run.aget_state(config)).next and pauses < MAX_TEST_PAUSES:
            pauses += 1
            values = await graph_run.ainvoke(Command(resume={"decision": "approved", "reason": "test run"}), config)
    finished = not (await graph_run.aget_state(config)).next
    return ok(
        {
            "status": "completed" if finished else "stopped",
            "pausesApproved": pauses,
            "visited": [v.split("@")[0] for v in values.get("visited", [])],
            "output": values.get("draft"),
            "endStatus": values.get("status"),
            "toolError": await _failed_step(graph_run, config),
        }
    )


@router.post("/{workflow_id}/publish-requests", response_model=Envelope[PublishReview], status_code=201)
async def request_publish(rt: Rt, me: Me, workflow_id: str, body: PublishInput) -> JSONResponse:
    """Compiles the graph to a definition and opens a `publish_request` review. Approved at once under the dev
    auto-approve setting, which publishes it: a graph version with its digest, and the pointer moved to it."""
    row = await changeable(rt, me, workflow_id, "publish")
    graph = _graph(body.graph)
    compiled = compile_graph(workflow_id, graph, await agent_pins(rt))
    if compiled.definition is None:
        raise Unprocessable(
            "The graph does not compile; validate it to see the failing checks.",
            code="checks_failing",
            details={"checks": [c.result() for c in compiled.checks if not c.passed]},
        )
    versions = await registry(rt).versions(workflow_id)
    live = next((v.graph for v in versions if v.version == row.published_version), None)
    decision = await decide(rt, area="workflows", team_id=row.team_id, old=live, new=graph)
    approved = not decision.review_required
    passed = sum(1 for c in compiled.checks if c.passed)
    to_version = (versions[0].version + 1) if versions else 1
    info: Json = {
        "workflowId": workflow_id,
        "workflowName": row.name,
        "fromVersion": row.published_version or 0,
        "toVersion": to_version,
        "note": body.note,
        "requestedBy": me.email,
        "changes": [],
        "validation": {"passed": passed, "total": len(compiled.checks), "regressions": 0, "checksFailing": 0},
        "digest": compiled.definition.digest(),
        # What a later decision publishes: the definition as compiled now, with the agent pins the reviewer saw.
        "definition": compiled.definition.model_dump(mode="json"),
        "graph": graph,
        **decision.record(),
    }
    async with isolation.request_transaction():  # a publish that fails leaves no approved request behind
        req = await agent_registry(rt).open_request(
            "workflow", workflow_id, to_version, note=body.note, by=me.actor, body=info, approved=approved
        )
        if approved:
            version = await publish(
                rt, workflow_id, compiled.definition, graph, note=body.note, by=str(req.decided_by), review_id=req.id
            )
            req = req.model_copy(update={"version": version, "body": {**info, "toVersion": version}})
    return ok(review_view(req, name=row.name, slug="", sla_hours=await sla_hours(rt)), status=201)


@router.post("/{workflow_id}/status", response_model=Envelope[Workflow])
async def set_status(rt: Rt, me: Me, _: Tx, workflow_id: str, body: StatusInput) -> JSONResponse:
    row = await changeable(rt, me, workflow_id, "change the status of")
    if body.status == "live" and row.published_version is None:
        raise Conflict("Publish this workflow before setting it live.", code="not_published")
    await registry(rt).update(workflow_id, status=body.status)
    return ok(await _view(rt, workflow_id))


@router.get("/{workflow_id}/versions", response_model=Envelope[list[Version]])
async def list_versions(rt: Rt, _: Tx, __: Reader, workflow_id: str) -> JSONResponse:
    row = await registry(rt).row(workflow_id)
    return ok(
        [
            {
                "version": v.version,
                "publishedAt": v.published_at,
                "publishedBy": v.published_by,
                "note": v.note,
                "changes": v.changes,
                "current": v.version == row.published_version,
            }
            for v in await registry(rt).versions(workflow_id)
        ]
    )


@router.post("/{workflow_id}/versions/{version}/restore", response_model=Envelope[Workflow])
async def restore_version(rt: Rt, me: Me, _: Tx, workflow_id: str, version: int) -> JSONResponse:
    """Copies a published version's graph into the draft; nothing publishes."""
    await changeable(rt, me, workflow_id, "restore a version of")
    v = next((v for v in await registry(rt).versions(workflow_id) if v.version == version), None)
    if v is None:
        raise NotFound(f"Workflow {workflow_id} version {version}")
    await registry(rt).update(workflow_id, draft=v.graph, draft_saved_at=now_iso(), draft_saved_by=me.email)
    return ok(await _view(rt, workflow_id))


@router.post("/{workflow_id}/pointer", response_model=Envelope[Workflow])
async def move_pointer(rt: Rt, me: Me, _: Tx, workflow_id: str, body: PointerInput) -> JSONResponse:
    """Points new threads at an already-published version, for a rollback; running threads keep theirs."""
    await changeable(rt, me, workflow_id, "roll back")
    if not any(v.version == body.version for v in await registry(rt).versions(workflow_id)):
        raise NotFound(f"Workflow {workflow_id} version {body.version}")
    await registry(rt).point_to(workflow_id, body.version, by=me.actor)
    return ok(await _view(rt, workflow_id))


class RunsQuery(BaseModel):
    page: int = Field(default=1, ge=1)
    pageSize: int = Field(default=25, ge=1, le=200)  # noqa: N815 - the console's query parameter
    status: list[str] = Field(default_factory=list[str])


@router.get("/{workflow_id}/runs", response_model=Envelope[ListResult[WorkflowRun]])
async def list_runs(rt: Rt, _: Tx, __: Reader, workflow_id: str, q: Annotated[RunsQuery, Query()]) -> JSONResponse:
    """The workflow's runs, most recently changed first then by id, a page at a time; `status` keeps those
    statuses, and the status counts are over every run."""
    await registry(rt).row(workflow_id)
    rows, total, counted = await run_rows(rt, workflow_id, q.status, (q.page - 1) * q.pageSize, q.pageSize)
    page: ListPage[WorkflowRunJSON] = {
        "data": rows,
        "pagination": pagination(total, q.page, q.pageSize),
        "facets": {"status": counted},
    }
    return ok(page)


@refs_router.get("", name="refs", tags=["workflows"], response_model=Envelope[list[WorkflowRef]])
async def workflow_refs(rt: Rt, caller: CurrentTenantCaller, _: Tx) -> JSONResponse:
    """Workflows by id, name and owning team: every one for a service holding `workflows:view` that governs calls on
    their behalf, the team's for a person with workflows.view. The registry is not yet partitioned by
    tenant (identity-and-tenancy.md); the route still requires a tenant, so callers key what they keep by it."""
    team = None if caller.kind == "service" else caller.team_id
    can(caller, "workflows", "view", team=team, what="the workflow list")
    reg = registry(rt)
    rows = await reg.refs_every_team() if team is None else [r for r in await reg.rows() if r.team_id == team]
    # By id: the registry reads are unordered, so a workflow updated a moment ago would otherwise move in the list.
    rows = sorted(rows, key=lambda r: r.id)
    refs = [{"id": r.id, "name": r.name, "teamId": r.team_id, "status": r.status} for r in rows]
    # Workflow definitions (v2) are grantable too: each one a version has been approved for, with its team; one
    # no team owns is listed with an empty team, and a grant for it is refused.
    for d in await engine_lifecycle.definitions(rt).summaries(team=team):
        if d.current_stage is None or (team is not None and d.team_id != team):
            continue
        owner = d.team_id or ""
        refs.append({"id": d.workflow_id, "name": d.name, "teamId": owner, "status": d.current_stage})
    return ok(refs)
