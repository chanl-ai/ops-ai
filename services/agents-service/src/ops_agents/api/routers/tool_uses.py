"""Which of a team's agents and workflows use each tool, for a plugin update's review: a person with
agents.view in their team, or a service holding `agents:view` for the team its token names.

An agent uses a tool its newest or published version grants (`toolIds`, operation names). A workflow uses it when it
runs such an agent (the agent's "used in", `used_in_all`, v1 and v2 alike) or a published v1 workflow's tool step names
it, or a v2 workflow's tool node does. Only the team's own agents and workflows are read: no team sees another's.

Every route here reads only this service's rows, so each answers in the request transaction (`Tx`): one connection, and
one moment for the agents, workflows and versions it joins."""

from __future__ import annotations

from typing import Annotated, Literal, TypeAlias, cast

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from ops_access import can
from ops_engine.node_types import FILES_TRIGGER
from ops_identity import CurrentTenantCaller
from ops_identity.fastapi import Tx
from ops_service_kit import narrow
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import Envelope, Json, JsonValue, Out

from ...store.pin_users import PinUsers
from ...store.reviews import ReviewStore
from ..account_names import account_uses_in
from ..acting_for import thread_person
from ..child_runs import engine_workflow, team_workflows
from ..deps import Runtime, runtime
from ..envelope import ok
from ..runs import graph_store
from ..workflow_registry import registry as workflow_registry
from .agents import used_in_all

router = APIRouter(prefix="/v1/tool-uses")
# Which of a team's workflows read each document type, for documents-service's delete of one.
document_type_router = APIRouter(prefix="/v1/document-type-uses")
account_router = APIRouter(prefix="/v1/account-uses")
# How many agents name each model alias, for models-service's alias list.
model_alias_router = APIRouter(prefix="/v1/model-alias-uses")
# Who approved one input of a held call, for tools-service before it mints the call's approval token.
review_approvals_router = APIRouter(prefix="/v1/review-approvals")
# Which workflows start from each watched folder, for Files' list and Stop watching.
watch_uses_router = APIRouter(prefix="/v1/watch-uses")
MAX_WATCHES = 100
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
MAX_TOOLS = 200


class ToolUser(Out):
    kind: Literal["agent", "workflow"]
    id: str
    name: str


async def tool_uses(rt: Runtime, team_id: str | None, tools: list[str]) -> dict[str, list[dict[str, str]]]:
    """For each tool name, the team's agents and workflows that use it, each `{kind, id, name}`, each once."""
    out: dict[str, list[dict[str, str]]] = {t: [] for t in tools}
    if team_id is None or not tools:
        return out

    def add(tool: str, use: dict[str, str]) -> None:
        if use not in out[tool]:
            out[tool].append(use)

    wanted = set(tools)
    holders: dict[str, set[str]] = {}
    names: dict[str, str] = {}
    # The team's agents' newest and published versions in one query, by agent then version: the newest name wins.
    for v in await PinUsers(rt.db).held_versions(team_id):
        granted = v.spec.get("toolIds")
        held = {str(t) for t in granted} & wanted if isinstance(granted, list) else set[str]()
        names[v.agent_id] = str(v.spec.get("name") or names.get(v.agent_id) or v.slug)
        if held:
            holders.setdefault(v.agent_id, set()).update(held)
    for agent_id, held in sorted(holders.items()):
        for t in sorted(held):
            add(t, {"kind": "agent", "id": agent_id, "name": names[agent_id]})
    if holders:
        runs = await used_in_all(rt)
        for agent_id, held in holders.items():
            for use in runs.get(agent_id, []):
                if not use.get("own"):
                    for t in sorted(held):
                        add(t, {"kind": "workflow", "id": str(use["workflowId"]), "name": str(use["workflowName"])})
    if rt.graph_store is not None:
        for w in await workflow_registry(rt).rows():
            if w.team_id != team_id or w.status == "deleted" or w.published_version is None:
                continue
            v = await rt.graph_store.version(w.id, w.published_version)
            for item in narrow.entries((v.definition if v else {}).get("nodes")):
                node = narrow.an_object(item, "workflow node")
                tool = str(narrow.an_object(node.get("config") or {}, "node config").get("tool") or "")
                if node.get("kind") == "tool" and tool in wanted:
                    add(tool, {"kind": "workflow", "id": w.id, "name": w.name})
    # A v2 workflow (the runner's) calls a tool from a tool node; its newest version counts, draft or live, so turning
    # an app off warns about a workflow before its next publish breaks, not after.
    for d in await team_workflows(rt):
        if d.get("archived_at"):
            continue
        for node in cast(list[Json], dict(d.get("definition") or {}).get("nodes") or []):
            tool = str(dict(cast(Json, node.get("parameters") or {})).get("operation") or "")
            if node.get("type") == "ops.action.tool" and tool in wanted:
                add(tool, {"kind": "workflow", "id": str(d["workflow_id"]), "name": str(d["name"])})
    # Agents then workflows, each by id: the registry reads are unordered, so an updated row would otherwise move.
    return {t: sorted(uses, key=lambda u: (u["kind"], u["id"])) for t, uses in out.items()}


@router.get("", response_model=Envelope[dict[str, list[ToolUser]]])
async def list_tool_uses(
    rt: Rt, caller: CurrentTenantCaller, _: Tx, tools: Annotated[str, Query(min_length=1, max_length=8000)]
) -> JSONResponse:
    """`tools` is a comma-separated list of tool names (operation names); each comes back with its users."""
    team = None if caller.kind == "service" else caller.team_id
    can(caller, "agents", "view", team=team, what="which agents and workflows use a tool")
    names = [n for n in dict.fromkeys(t.strip() for t in tools.split(",")) if n][:MAX_TOOLS]
    return ok(await tool_uses(rt, caller.team_id, names))


async def document_type_uses(rt: Runtime, types: list[str]) -> dict[str, list[dict[str, str]]]:
    """For each document type id, the acting team's workflows whose newest version, draft or live, has a step that
    reads it (`parameters.documentType.id`), each `{kind, id, name}` once."""
    out: dict[str, list[dict[str, str]]] = {t: [] for t in types}
    for d in await team_workflows(rt):
        if d.get("archived_at"):
            continue
        for node in cast(list[Json], dict(d.get("definition") or {}).get("nodes") or []):
            ref = dict(cast(Json, node.get("parameters") or {})).get("documentType")
            type_id = str(ref.get("id") or "") if isinstance(ref, dict) else ""
            use = {"kind": "workflow", "id": str(d["workflow_id"]), "name": str(d["name"])}
            if type_id in out and use not in out[type_id]:
                out[type_id].append(use)
    return out


@document_type_router.get(
    "", name="document_type_uses", tags=["workflows"], response_model=Envelope[dict[str, list[ToolUser]]]
)
async def list_document_type_uses(
    rt: Rt, caller: CurrentTenantCaller, _: Tx, types: Annotated[str, Query(min_length=1, max_length=8000)]
) -> JSONResponse:
    """`types` is a comma-separated list of document type ids; each comes back with the workflows that read it. A
    person with workflows.view in their team, or a service holding `workflows:view` for the team its token names."""
    team = None if caller.kind == "service" else caller.team_id
    can(caller, "workflows", "view", team=team, what="which workflows read a document type")
    names = [n for n in dict.fromkeys(t.strip() for t in types.split(",")) if n][:MAX_TOOLS]
    return ok(await document_type_uses(rt, names))


class AccountUsers(Out):
    """The definitions that name one account of an app: what blocks its delete and warns before its rename."""

    drafts: int
    published: int
    workflows: list[str]
    agents: list[str]


@account_router.get("", response_model=Envelope[AccountUsers])
async def list_account_uses(
    rt: Rt,
    caller: CurrentTenantCaller,
    _: Tx,
    app: Annotated[str, Query(min_length=1, max_length=120)],
    name: Annotated[str, Query(min_length=1, max_length=200)],
) -> JSONResponse:
    """The acting team's workflow drafts and published versions, and agents, naming the account `name` of `app`;
    tools-service asks before it deletes an account."""
    team = None if caller.kind == "service" else caller.team_id
    can(caller, "agents", "view", team=team, what="who names an account")
    found = await account_uses_in(rt, str(caller.team_id), app, name)
    return ok(AccountUsers(**found).model_dump(by_alias=True))


async def model_alias_uses(rt: Runtime, team_id: str | None, aliases: list[str]) -> dict[str, int]:
    """For each alias, how many agents name it on their newest or published version: the tenant's agents for a
    service that names no team, else `team_id`'s. An agent naming no alias runs on the runtime's, which is not
    counted here."""
    wanted = set(aliases)
    holders: dict[str, set[str]] = {a: set() for a in aliases}
    for v in await PinUsers(rt.db).held_versions(team_id):
        model = v.spec.get("model")
        if isinstance(model, str) and model in wanted:
            holders[model].add(v.agent_id)
    return {a: len(ids) for a, ids in holders.items()}


@model_alias_router.get("", name="model_alias_uses", tags=["agents"], response_model=Envelope[dict[str, int]])
async def list_model_alias_uses(
    rt: Rt, caller: CurrentTenantCaller, _: Tx, aliases: Annotated[str, Query(min_length=1, max_length=8000)]
) -> JSONResponse:
    """`aliases` is a comma-separated list of alias names; each comes back with how many agents name it. A person
    with agents.view counts their team's agents; a service holding `agents:view` with no team counts the tenant's."""
    team = None if caller.kind == "service" else caller.team_id
    can(caller, "agents", "view", team=team, what="how many agents name a model alias")
    names = [n for n in dict.fromkeys(a.strip() for a in aliases.split(",")) if n][:MAX_TOOLS]
    return ok(await model_alias_uses(rt, team, names))


class ReviewApprovers(Out):
    """The people whose recorded approval names this exact input of the call, and the person the thread acts for:
    its owner, or the engine run's starter; null when no person started it."""

    approvers: list[str]
    asked_by: str | None


@review_approvals_router.get("", response_model=Envelope[ReviewApprovers])
async def list_review_approvals(
    rt: Rt,
    caller: CurrentTenantCaller,
    _: Tx,
    thread: Annotated[str, Query(min_length=1, max_length=80)],
    step: Annotated[str, Query(min_length=1, max_length=200)],
    input_hash: Annotated[str, Query(alias="inputHash", min_length=1, max_length=128)],
) -> JSONResponse:
    """The approvers recorded for input `inputHash` of the call `step` on thread or run `thread`, in the caller's
    team, for tools-service (a service token holding `agents:view`). tools-service mints an approval only for the
    approvers listed here, so a caller cannot name a reviewer who never decided."""
    can(caller, "agents", "view", what="who approved a call")
    rows = await ReviewStore(rt.db).approvals_of_input(thread, step, input_hash)
    asked_by = await thread_person(graph_store(rt).engine, graph_store(rt), thread)
    return ok(ReviewApprovers(approvers=sorted({a for a, _ in rows}), asked_by=asked_by).model_dump(by_alias=True))


class WatchUser(Out):
    workflow_id: str
    name: str
    # The live version's trigger names the watch; false for a draft only.
    live: bool


def _watch_of(definition: Json) -> str:
    for node in cast(list[Json], definition.get("nodes") or []):
        if node.get("type") == FILES_TRIGGER:
            watch = dict(cast(Json, node.get("parameters") or {})).get("watch")
            return watch if isinstance(watch, str) else ""
    return ""


async def watch_uses(rt: Runtime, watches: list[str]) -> dict[str, list[dict[str, JsonValue]]]:
    """For each watch id, the acting team's workflows whose newest or live version has a Files changed trigger on
    it, each once with whether the live version does."""
    out: dict[str, list[dict[str, JsonValue]]] = {w: [] for w in watches}
    for d in await team_workflows(rt):
        if d.get("archived_at"):
            continue
        workflow, name = str(d["workflow_id"]), str(d["name"])
        newest = _watch_of(dict(d.get("definition") or {}))
        if d.get("stage") == "live":
            live = newest
        else:
            served = await engine_workflow(rt, workflow)
            live = _watch_of(dict(served.definition)) if served is not None else ""
        for watch in {newest, live} - {""}:
            if watch in out:
                out[watch].append({"workflowId": workflow, "name": name, "live": watch == live})
    return out


@watch_uses_router.get("", name="watch_uses", tags=["workflows"], response_model=Envelope[dict[str, list[WatchUser]]])
async def list_watch_uses(
    rt: Rt,
    caller: CurrentTenantCaller,
    _: Tx,
    watch_ids: Annotated[list[str], Query(alias="watchIds", min_length=1, max_length=MAX_WATCHES)],
) -> JSONResponse:
    """Files' question before it lists or stops watching folders: a service holding `workflows:view` for the team
    its token names. A person reads a workflow's trigger on the workflow itself."""
    if caller.kind != "service":
        raise Forbidden("Only files-service asks which workflows use a watched folder.", code="scope_required")
    can(caller, "workflows", "view", team=None, what="which workflows use a watched folder")
    return ok(await watch_uses(rt, list(dict.fromkeys(watch_ids))))
