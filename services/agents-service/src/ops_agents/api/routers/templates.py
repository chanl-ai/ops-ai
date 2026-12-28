"""`/v1/templates`: the agents, skills and workflows a team may install from its plugins; and `/v1/resources`, Add to
team: the preview of what a set of resources brings, the copy that makes the team's own record, and an update taken
from a newer template.

Only the detach answers in one request transaction (`Tx`): it reads and writes this service's rows alone. Every other
route asks tools-service for the team's templates, and a copy also asks documents-service for its document types, so
those take none and no connection is held while another service answers.

tools-service is the one service that loads plugins; it answers the templates of the plugins on for the acting team,
with each body (`GET /v1/plugin-templates`). A copy is made through the checks its create route makes, called here
rather than copied, so a copy can never be something a person's create would refuse. Where a copy came from is a
`template_copies` row; the copy itself is an ordinary draft the team edits and publishes through its review.

A template names the other resources of its plugin it cannot run without (`requires.resources`, declared in the
manifest): a workflow is copied only once the team holds the agents its steps run, and its steps are pointed at the
team's copies. Document types are documents-service's; a workflow's document type steps are pointed at the copies
that service holds.

The routes act in the caller's team and refuse a call that names none, since a copy saved with no team would be every
team's. `source` is `plugin:<plugin id>` now; a built-in pack is another source later, on the same routes."""

from __future__ import annotations

import copy as deep
import json
from typing import Annotated, Literal, TypeAlias, cast

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError

from ops_contracts.templates import CopyRef, Installed, TemplateRequires
from ops_documents_client import DocumentsClient, DocumentsRefused
from ops_identity import ServiceCallError, ServiceUnreachable
from ops_identity.fastapi import Tx
from ops_service_kit.errors import (
    ApiError,
    Conflict,
    Forbidden,
    NotFound,
    ServiceUnavailable,
    Unprocessable,
    ValidationFailed,
)
from ops_service_kit.http import Envelope, In, Json, JsonList, JsonValue, ListResult, Out, page_rows
from ops_service_kit.ids import new_id
from ops_service_kit.listing import ListQuery
from ops_service_kit.names import Name
from ops_service_kit.narrow import json_object
from ops_service_kit.template_merge import Choice, FieldOutcome, Strictness, apply, merge

from ...store.agent_registry import SPEC_FIELDS
from ...store.guardrails import GuardrailConfig
from ...store.skills import LABELS as SKILL_LABELS
from ...store.template_copies import TemplateCopies, TemplateCopyRow
from ...store.tenancy import current_team
from ..agent_governance import starting_people
from ..agent_registry import GUARDRAILS, AgentCaps, AgentSpec, registry
from ..auth import Principal, caller, maker, reader_of, require_builder
from ..child_runs import team_workflows
from ..deps import Runtime, runtime
from ..envelope import ok
from ..guardrails import check_config as check_guardrail
from ..guardrails import guardrails
from ..skills import check_content, skills

# The agent create route's own checks, called rather than copied, so a copy is refused exactly as a create is.
from . import agents as agent_routes
from . import template_types as tt
from .agents import require_known_alias
from .engine import DefinitionInput, create_definition, definitions
from .skills import SkillCreateInput
from .template_types import OfferedTemplate
from .tool_catalog import held_loading, known_tools

router = APIRouter(prefix="/v1/templates")
# Add to team in the screen's words: a resource is an agent, skill or workflow an app brings, copied into the
# team. documents-service answers the same copy route for document types.
resources = APIRouter(prefix="/v1/resources")
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(caller)]  # noqa: UP040


Maker: TypeAlias = Annotated[Principal, Depends(maker)]  # noqa: UP040

Kind = Literal["agent", "skill", "workflow", "guardrail", "case_type", "task_type"]
KINDS: tuple[Kind, ...] = ("agent", "skill", "workflow", "guardrail", "case_type", "task_type")
# Every kind this service keeps copy links for, which a detach looks a record up under.
COPY_KINDS: tuple[Kind, ...] = KINDS
# Every kind an app brings, for a preview that spans services.
AnyKind = Literal[
    "agent", "skill", "workflow", "guardrail", "case_type", "task_type", "document_type", "knowledge_source"
]
# The area a kind's create is checked in, as its create route checks it.
AREAS: dict[str, str] = {
    "agent": "agents",
    "skill": "skills",
    "workflow": "workflows",
    "guardrail": "guardrails",
    "case_type": "workflows",
    "task_type": "workflows",
}
# What a kind is called in a sentence a person reads.
NOUNS: dict[str, tuple[str, str]] = {
    "agent": ("an agent", "agents"),
    "skill": ("a skill", "skills"),
    "workflow": ("a workflow", "workflows"),
    "guardrail": ("a guardrail", "guardrails"),
    "case_type": ("a case type", "case types"),
    "task_type": ("a task type", "task types"),
    "document_type": ("a document type", "document types"),
    "knowledge_source": ("a knowledge source", "knowledge sources"),
}
# The service that makes each kind's copy; a preview names it so the caller sends each add to the right one.
SERVICES: dict[str, str] = {
    "agent": "agents",
    "skill": "agents",
    "workflow": "agents",
    "guardrail": "agents",
    "case_type": "agents",
    "task_type": "agents",
    "document_type": "documents",
    "knowledge_source": "kb",
}
# A preview's add order: what nothing depends on first, so every copy finds the copies it needs.
ORDER: dict[str, int] = {
    "document_type": 0,
    "skill": 0,
    "guardrail": 0,
    "knowledge_source": 0,
    "case_type": 0,
    "task_type": 0,
    "agent": 1,
    "workflow": 2,
}
State = Literal["available", "added", "update_available", "removed_upstream"]
MAX_PLAN = 50


class TemplatePlugin(Out):
    id: str
    title: str
    version: str


class AddCell(Out):
    # The roles grid cell a person needs to add this resource, so another service listing it says the same.
    area: str
    action: str


class RemoveCell(Out):
    # The grid cell the copy's own delete checks, and the record's creator where that cell may be held on one's own
    # records only (a skill), so another service listing it answers whether the caller may remove it.
    area: str
    action: str
    owner: str | None = None


class TemplateView(Out):
    source: str
    plugin: TemplatePlugin
    kind: Kind
    id: str
    version: int
    title: str
    requires: TemplateRequires
    installed: Installed
    # available: no copy yet; added: a copy of what the app ships now; update_available: the app ships a newer or
    # changed template than the copy was made from; removed_upstream: the team holds a copy the app no longer ships.
    state: State
    # Whether the caller's roles let them add it and its app's tools may run for the team, so a screen offers Add only
    # then.
    can_add: bool
    # Why its app is off for the team when the copy needs the app's tools, naming who turns it on; None otherwise.
    off: str | None = None
    add_cell: AddCell
    remove_cell: RemoveCell | None = None
    # The team's newest live copy, which Open, Remove and an update act on.
    copy_: CopyRef | None = Field(default=None, alias="copy")


class InstallInput(In):
    # The version listed now when left out; another one is 404 template_version_not_found.
    version: int | None = Field(default=None, ge=1)
    # The copy's name; the template's when left out. A name the team already uses for the kind is 409 name_taken.
    name: Name | None = None
    # The team's own knowledge bases and model alias for the template's bindings; a binding left out is named in
    # `needs` and the copy is made without it.
    knowledge_bases: list[str] = Field(default_factory=list[str], max_length=20)
    model_alias: str | None = Field(default=None, min_length=1, max_length=200)
    # Copies of other services the workflow's steps should name, by resource: the document types documents-service
    # made earlier in the same add. Left out, documents-service is asked for the team's copy.
    copies: dict[str, str] = Field(default_factory=dict[str, str], max_length=50)


class Installation(Out):
    copy_: CopyRef = Field(alias="copy")
    created: bool
    # A binding the install left for the person: `{"knowledgeBase": "<what it is>"}` or `{"modelAlias": "<what>"}`.
    needs: list[dict[str, str]]


class PlanInput(In):
    # The resources the person ticked, each `<source>:<template id>`.
    resources: list[str] = Field(min_length=1, max_length=MAX_PLAN)


class PlanRefusal(Out):
    code: str
    message: str
    # For name_taken: a name the copy could take instead.
    suggestion: str | None = None


class PlanItem(Out):
    resource: str
    kind: AnyKind
    title: str
    # Which service makes the copy: agents, documents or kb.
    service: str
    # The ticked resources that bring this one with them; empty for one the person ticked.
    brought_by: list[str]
    # The team's copy, when it holds one: used as it is, not copied again.
    held: CopyRef | None = None
    held_record_id: str | None = None
    tools: list[str]
    # Bindings the person fills before the add: `{"knowledgeBase": "<what>"}`, `{"modelAlias": "<what>"}`.
    bindings: list[dict[str, str]]
    refusal: PlanRefusal | None = None


class Plan(Out):
    # Every resource to make or use, in the order the adds run.
    items: list[PlanItem]
    # Whether every item that is not held can be made by the caller now.
    ready: bool


class TemplateNotFound(ApiError):
    status = 404
    code = "template_not_found"


def _team(me: Principal) -> str:
    """The team the request acts in. A dev session acts across teams, so a copy it saved would be no team's (every
    team's, engine.py's definition save); templates are installed into one team, so such a call is refused."""
    team = current_team()
    if not team or (me.team_id and me.team_id != team):
        raise ValidationFailed("Templates are installed into one team; this call acts in none.", code="team_required")
    return team


async def _offered(rt: Runtime, team: str) -> list[Json]:
    """Every resource the plugins on for the team bring, of every kind, from tools-service. The token names the team:
    the gateway's client names none by itself, and tools-service lists templates per team."""
    tools = rt.tool_reviews
    if tools is None:
        raise ServiceUnavailable("Templates come from tools-service, and this service has no address for it.")
    try:
        return cast(list[Json], await tools.tools.get("/v1/plugin-templates", team=team))
    except (ServiceCallError, ServiceUnreachable) as e:
        raise ServiceUnavailable("tools-service did not answer with the team's templates. Try again shortly.") from e


async def _templates(rt: Runtime, team: str) -> list[OfferedTemplate]:
    """`_offered` read as the templates they are: a view of the answer, never rebuilt, so each body is copied and
    digested exactly as tools-service sent it."""
    return cast(list[OfferedTemplate], await _offered(rt, team))


def _copy_view(row: TemplateCopyRow) -> Json:
    keys = ("id", "kind", "record_id", "source", "template_id", "version", "detached_at")
    return CopyRef.model_validate({k: getattr(row, k) for k in keys}).model_dump(by_alias=True)


def _may_add(me: Principal, kind: str, team: str) -> bool:
    try:
        require_builder(me, area=AREAS[kind], team_id=team, action="create", what=NOUNS[kind][0])
    except Forbidden:
        return False
    return True


def _require_add(me: Principal, kind: str, team: str) -> None:
    """The kind's create check; its refusal names who may add it, never a grid cell or a team id."""
    require_builder(me, area=AREAS[kind], team_id=team, action="create", what=NOUNS[kind][0])


def _state(installed: Json, offered: bool) -> State:
    if not offered:
        return "removed_upstream"
    if installed["copies"] == 0:
        return "available"
    return "update_available" if installed["newerAvailable"] or installed["changed"] else "added"


async def _record_name(rt: Runtime, kind: str, record_id: str) -> str | None:
    """The copy's own name now, or None once its record is gone."""
    try:
        if kind == "agent":
            row = await registry(rt).row(record_id)
            return str((await registry(rt).version(record_id, row.version)).spec.get("name") or "")
        if kind == "skill":
            row = await skills(rt).row(record_id)
            found = await skills(rt).version(record_id, row.version)
            return str((found.content if found else {}).get("name") or "")
        if kind == "guardrail":
            held = await guardrails(rt).find(record_id)
            return held.name if held else None
    except NotFound:
        return None
    if kind in tt.TYPE_KINDS:
        return await tt.name(rt, kind, record_id)
    found = await definitions(rt).row(record_id, team=current_team())
    return found.name if found else None


async def _record_digest(rt: Runtime, kind: str, record_id: str) -> str | None:
    """The digest of the record's newest version, which an edit moves."""
    try:
        if kind == "agent":
            row = await registry(rt).row(record_id)
            return (await registry(rt).version(record_id, row.version)).digest
        if kind == "skill":
            skill = await skills(rt).row(record_id)
            found = await skills(rt).version(record_id, skill.version)
            return found.digest if found else None
        if kind == "guardrail":
            guardrail = await guardrails(rt).row(record_id)
            held = await guardrails(rt).version(record_id, guardrail.version)
            return held.digest if held else None
    except NotFound:
        return None
    if kind in tt.TYPE_KINDS:
        return await tt.digest(rt, kind, record_id)
    found = await definitions(rt).row(record_id, team=current_team())
    return found.digest if found else None


@router.get("", tags=["templates"], name="list", response_model=Envelope[ListResult[TemplateView]])
async def list_templates(
    rt: Rt,
    me: Annotated[Principal, Depends(reader_of("agents"))],
    q: ListQuery,
    kind: Annotated[Kind | None, Query()] = None,
    source: Annotated[str | None, Query(max_length=200)] = None,
) -> JSONResponse:
    """The agents, skills and workflows the team's plugins bring, each with its state for the team, the copies the team
    holds of it and whether the caller may add it; `source` keeps one plugin's. A copy whose template the app no longer
    ships, while the app is still on, is listed too, as `removed_upstream`; a copy of an app turned off for the team
    reads `added`, with nothing to add. A page of the shared list query: `search` matches the title and the plugin's
    title; the rows come from the plugins rather than a table, so `page_rows` pages them."""
    team = _team(me)
    held = await TemplateCopies(rt.db).of_team()
    offered = await _templates(rt, team)
    on_sources = {str(t["source"]) for t in offered}
    out: list[Json] = []
    shipped: set[tuple[str, str]] = set()
    for t in offered:
        if t.get("kind") not in KINDS or kind not in (None, t["kind"]):
            continue
        if source is not None and t["source"] != source:
            continue
        shipped.add((str(t["source"]), str(t["id"])))
        mine = [c for c in held if c.source == t["source"] and c.template_id == t["id"]]
        newest = max((c.version for c in mine), default=None)
        latest = max(mine, key=lambda c: (c.version, c.installed_at), default=None)
        installed: Json = {
            "copies": len(mine),
            "version": newest,
            "newerAvailable": newest is not None and newest < t["version"],
            "changed": latest is not None and bool(t.get("digest")) and latest.digest != t.get("digest"),
        }
        view = {k: t[k] for k in ("source", "plugin", "kind", "id", "version", "title", "requires")}
        out.append(
            TemplateView.model_validate(
                view
                | {
                    "installed": installed,
                    "state": _state(installed, True),
                    "canAdd": _may_add(me, t["kind"], team) and _off(t) is None,
                    "off": _off(t),
                    "addCell": {"area": AREAS[t["kind"]], "action": "create"},
                    "removeCell": await _remove_cell(rt, latest) if latest else None,
                    "copy": _copy_view(latest) if latest else None,
                }
            ).model_dump(by_alias=True)
        )
    plugins = {str(t["source"]): t["plugin"] for t in offered}
    for c in held:
        at = (c.source, c.template_id)
        if at in shipped or kind not in (None, c.kind):
            continue
        if source is not None and c.source != source:
            continue
        name = await _record_name(rt, c.kind, c.record_id)
        if name is None:
            continue
        shipped.add(at)
        installed: Json = {"copies": 1, "version": c.version, "newerAvailable": False, "changed": False}
        out.append(
            TemplateView.model_validate(
                {
                    "source": c.source,
                    "plugin": plugins.get(c.source) or _plugin_of(c.source),
                    "kind": c.kind,
                    "id": c.template_id,
                    "version": c.version,
                    "title": name,
                    "requires": {"tools": [], "bind": []},
                    "installed": installed,
                    "state": "removed_upstream" if c.source in on_sources else "added",
                    "canAdd": False,
                    "addCell": {"area": AREAS[c.kind], "action": "create"},
                    "removeCell": await _remove_cell(rt, c),
                    "copy": _copy_view(c),
                }
            ).model_dump(by_alias=True)
        )
    return ok(page_rows(out, q, search=_searched, key=lambda t: f"{t['source']}:{t['id']}"))


async def _remove_cell(rt: Runtime, copy: TemplateCopyRow) -> Json:
    """The cell the copy's delete route checks: an agent's or workflow's delete, and a skill's delete held on one's own
    skills, so the skill's creator is named."""
    kind, record = copy.kind, copy.record_id
    if kind != "skill":
        return {"area": AREAS[kind], "action": "delete"}
    try:
        created_by = (await skills(rt).row(record)).created_by
    except NotFound:
        created_by = None
    return {"area": "skills", "action": "delete", "owner": created_by}


def _plugin_of(source: str) -> dict[str, str]:
    """A source tools-service does not list for the team (its app is off): named by its id alone."""
    plugin = source.removeprefix("plugin:")
    return {"id": plugin, "title": plugin, "version": ""}


async def _record_exists(rt: Runtime, kind: str, record_id: str) -> bool:
    """Whether the copy's record still stands; a deleted one lets the template be installed again."""
    return await _record_name(rt, kind, record_id) is not None


async def _names_in_use(rt: Runtime, kind: str) -> set[str]:
    """The names the team's records of this kind carry now, folded for comparison."""
    if kind == "agent":
        rows = await registry(rt).rows()
        named = await registry(rt).named_versions({(r.id, r.version) for r in rows})
        return {name.casefold() for name, _ in named.values()}
    if kind == "workflow":
        return {str(d["name"]).casefold() for d in await team_workflows(rt) if not d.get("archived_at")}
    if kind in tt.TYPE_KINDS:
        return await tt.names_in_use(rt, kind, current_team() or "")
    if kind == "guardrail":
        return {r.name.casefold() for r in await guardrails(rt).rows()}
    # A skill's name is unique by its slug, which the skill store refuses as name_taken itself.
    return set()


def _name_taken(kind: str, name: str, app: str) -> Conflict:
    return Conflict(
        f"Your team already has {NOUNS[kind][0]} named {name}. Add this one under another name, such as {name}, {app}.",
        code="name_taken",
        details={"suggestion": f"{name}, {app}"},
    )


def _spec_of(t: OfferedTemplate, name: str, model: str, tools: list[str], bases: list[str]) -> Json:
    b = t.get("body") or {}
    role = str(b.get("role") or t["title"])
    spec: AgentSpec = {
        "name": name,
        "role": role,
        "model": model,
        "channels": list(cast(list[str], b.get("channels") or ["chat"])),
        "instructions": str(b.get("instructions") or f"You are {name}. {role}"),
        "toolIds": tools,
        "collections": list(bases),
        "suggestions": [],
        "guardrails": cast(AgentCaps, GUARDRAILS),
    }
    return cast(Json, spec)


async def _loading_needed(rt: Runtime, t: OfferedTemplate) -> list[str]:
    """The tools the template needs that only load knowledge. They are offered to nobody, so the copy holds them because
    its template does: no run of an agent is handed one."""
    wanted = list(t["requires"]["tools"])
    offered = {x["id"] for x in await known_tools(rt, fresh=True)} if wanted else set[str]()
    return list(await held_loading(rt, wanted, offered))


async def _make_agent(rt: Runtime, me: Principal, team: str, t: OfferedTemplate, body: InstallInput) -> str:
    """The agent create route's spec, through its checks: the tools offered to the team (400 `unknown_tool`,
    `_loading_needed` aside), the team's knowledge bases (422 `unknown_knowledge_base`) and a served model alias (422
    `unknown_model_alias`)."""
    b = t.get("body") or {}
    tools = await agent_routes.checked_tools(rt, list(t["requires"]["tools"]), await _loading_needed(rt, t))
    await agent_routes.check_knowledge(rt, body.knowledge_bases, [])
    model = body.model_alias or str(b.get("model") or "")
    await require_known_alias(rt, model)
    name = body.name or str(b.get("name") or t["title"])
    owner, sponsor = await starting_people(rt, me, team)
    spec = _spec_of(t, name, model, tools, body.knowledge_bases)
    return await registry(rt).create(spec, by=me.actor, team_id=team, owner=owner, sponsor=sponsor)


async def _skill_content(rt: Runtime, team: str, t: OfferedTemplate | Json, name: str, bases: list[str]) -> Json:
    """The skill create route's content, through `check_content` (a tool the team is not offered is refused,
    `_loading_needed` aside). The team assistant's turn-on passes an answer of `_offered` as it came."""
    t = cast(OfferedTemplate, t)
    b = t.get("body") or {}
    try:
        fields = SkillCreateInput.model_validate(
            {
                **{k: v for k, v in b.items() if k not in ("tool_ids", "toolIds", "owner_team", "ownerTeam", "origin")},
                "name": name,
                "owner_team": team,
                "tool_ids": list(t["requires"]["tools"]),
                "knowledge_bases": list(bases),
                "origin": "imported",
            }
        )
    except ValidationError as e:
        # The request is well formed and the template is not, so 422 as a workflow failing the engine's checks.
        fields_wrong = sorted({".".join(str(p) for p in err["loc"]) for err in e.errors()})
        raise Unprocessable(
            f"{t['title']} version {t['version']} is not a skill this service can make: {', '.join(fields_wrong)}.",
            code="template_invalid",
            details={"fields": fields_wrong},
        ) from e
    # A template needs only its own app's tools (the plugin SDK checks it), so the app is each one's module.
    brought: JsonList = [{"toolId": x, "name": x, "module": t["plugin"]["title"]} for x in await _loading_needed(rt, t)]
    return await check_content(rt, fields.model_dump(by_alias=True), brought=brought)


async def _make_skill(rt: Runtime, me: Principal, team: str, t: OfferedTemplate, body: InstallInput) -> str:
    """A draft skill owned by the team, marked imported."""
    b = t.get("body") or {}
    content = await _skill_content(rt, team, t, body.name or str(b.get("name") or t["title"]), body.knowledge_bases)
    return await skills(rt).create(content, owner_team=team, team_id=team, origin="imported", by=me.actor)


async def _make_guardrail(rt: Runtime, me: Principal, team: str, t: OfferedTemplate, name: str) -> str:
    """An unpublished guardrail owned by the team, through the guardrail create route's own config checks."""
    config = _guardrail_config(t)
    return await guardrails(rt).create(
        name=name, kind="blocked_topics", config=config, owner=str(t["plugin"]["title"]), team_id=team, by=me.actor
    )


def _guardrail_config(t: OfferedTemplate) -> GuardrailConfig:
    """The template's rule as a version holds it (check_config: normalised, refused when it could never fire)."""
    return check_guardrail("blocked_topics", t.get("body") or {})


def _pointed(definition: Json, records: dict[str, str]) -> Json:
    """The definition with each agent step and document type step that names a template id of `records` pointed at
    the team's copy of it instead."""
    out = deep.deepcopy(definition)
    for node in cast(list[Json], out.get("nodes") or []):
        params = cast(Json, node.get("parameters") or {})
        if node.get("type") == "ops.ai.agent" and str(params.get("agent") or "") in records:
            params["agent"] = records[str(params["agent"])]
        doc_type = params.get("documentType")
        if isinstance(doc_type, dict):
            ref = cast(Json, doc_type)
            if str(ref.get("id") or "") in records:
                ref["id"] = records[str(ref["id"])]
                ref.pop("version", None)
    return out


async def _make_workflow(
    rt: Runtime, me: Principal, t: OfferedTemplate, body: InstallInput, records: dict[str, str]
) -> str:
    """The workflow definition create route itself, so the engine's checks, the AI steps setting and pinning all
    apply; the copy gets an id of its own, since a workflow id belongs to one team, and its steps run the team's
    copies of the resources it needs."""
    definition = _pointed(dict(t.get("body") or {}), records)
    base = str(definition.get("id") or t["id"]).replace("-", "_")
    definition["id"] = f"{base}_{new_id('x').split('_', 1)[1][:6]}"
    if body.name:
        definition["name"] = body.name
    answer = await create_definition(rt, me, DefinitionInput(definition=definition))
    return str(json.loads(bytes(answer.body))["data"]["workflowId"])


def _needs(t: OfferedTemplate, bases: list[str], alias: str | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for bind in t["requires"].get("bind") or []:
        if "knowledge_base" in bind and not bases:
            out.append({"knowledgeBase": bind["knowledge_base"]})
        if "model_alias" in bind and not alias:
            out.append({"modelAlias": bind["model_alias"]})
    return out


def resource_ref(resource: str) -> tuple[str, str]:
    """`<source>:<template id>` as the app's resource list names it; the source carries a colon of its own
    (`plugin:<id>`), so the template id is what follows the last one."""
    source, _, template_id = resource.rpartition(":")
    if not source or not template_id:
        raise TemplateNotFound(f"No resource {resource}; a resource is named <source>:<template id>.")
    return source, template_id


def _documents(rt: Runtime) -> DocumentsClient | None:
    if not rt.settings.documents_url:
        return None
    return DocumentsClient.from_settings(rt.settings, service="agents", scopes=["documents:view"])


async def _held_documents(rt: Runtime, me: Principal, team: str) -> dict[str, str]:
    """By resource, the record of the team's copy of each document type documents-service holds; empty when this
    service has no address for it."""
    documents = _documents(rt)
    if documents is None:
        return {}
    try:
        rows = await documents.template_copies(me.tenant_id, team)
    except (DocumentsRefused, ServiceUnreachable):
        return {}
    finally:
        await documents.aclose()
    return {
        f"{r['source']}:{r['id']}": str(json_object(r["copy"]).get("recordId"))
        for r in rows
        if r.get("copy") and r.get("state") != "available"
    }


async def _held_records(rt: Runtime, wanted: list[str]) -> dict[str, str]:
    """By resource, the record of the team's newest live copy of each of this service's kinds in `wanted`, at any
    version (a copy of an older version still runs)."""
    out: dict[str, str] = {}
    held = await TemplateCopies(rt.db).of_team()
    for resource in wanted:
        source, template_id = resource_ref(resource)
        mine = [c for c in held if c.source == source and c.template_id == template_id]
        for c in sorted(mine, key=lambda c: (c.version, c.installed_at), reverse=True):
            if await _record_exists(rt, c.kind, c.record_id):
                out[resource] = c.record_id
                break
    return out


async def _dependencies(
    rt: Runtime,
    me: Principal,
    team: str,
    t: OfferedTemplate,
    *,
    offered: dict[str, OfferedTemplate],
    given: dict[str, str],
) -> dict[str, str]:
    """Template id to the team's record for each resource the template needs, or 422 `dependency_missing` naming every
    one the team does not hold yet; nothing is made then."""
    wanted = [str(r) for r in t["requires"].get("resources") or []]
    if not wanted:
        return {}
    records = await _held_records(rt, [r for r in wanted if (offered.get(r) or {}).get("kind") in KINDS])
    if any((offered.get(r) or {}).get("kind") == "document_type" and r not in given for r in wanted):
        records |= await _held_documents(rt, me, team)
    records |= {r: v for r, v in given.items() if r in wanted}
    missing = [r for r in wanted if r not in records]
    if missing:
        titles = [str((offered.get(r) or {}).get("title") or resource_ref(r)[1]) for r in missing]
        names = " and ".join(titles)
        raise Unprocessable(
            f"{t['title']} needs {names}, which your team has not added. Add {names} first, or add them together.",
            code="dependency_missing",
            details={"missing": [{"resource": r, "title": n} for r, n in zip(missing, titles, strict=True)]},
        )
    return {resource_ref(r)[1]: records[r] for r in wanted}


def _off(t: OfferedTemplate) -> str | None:
    """Why the template cannot be copied yet: its app is off for the team and the copy would grant the app's tools,
    which do not run for the team. A template needing no tool (a starter skill, a task type) copies either way."""
    requires = t.get("requires") or {}
    return str(t.get("off")) if t.get("off") and requires.get("tools") else None


def _template(offered: dict[str, OfferedTemplate], source: str, template_id: str) -> OfferedTemplate:
    t = offered.get(f"{source}:{template_id}")
    if t is None or t.get("kind") not in KINDS:
        raise TemplateNotFound(f"No template {template_id} from {source} for this team.")
    if (off := _off(t)) is not None:
        raise Unprocessable(f"{t['title']} uses its app's tools. {off}", code="app_off")
    return t


@resources.post(
    "/{resource}/copies",
    tags=["resources"],
    name="copy",
    response_model=Envelope[Installation],
    status_code=201,
    responses={200: {"model": Envelope[Installation], "description": "The team already holds a copy of this version"}},
)
async def copy_resource(rt: Rt, me: Maker, resource: str, body: InstallInput) -> JSONResponse:
    """Add to team: makes the team's own copy of the resource, 201 with it, or 200 with the copy the team already holds
    of this version. 404 `template_not_found` when the team's apps bring no such resource (its app off for the team),
    `template_version_not_found` for a version they do not ship; 409 `name_taken` when the team already has a record
    of the kind by that name; 422 `dependency_missing` naming each resource it needs that the team has not added."""
    source, template_id = resource_ref(resource)
    team = _team(me)
    offered = {f"{x['source']}:{x['id']}": x for x in await _templates(rt, team)}
    t = _template(offered, source, template_id)
    if body.version is not None and body.version != t["version"]:
        raise TemplateNotFound(
            f"{source} ships {template_id} version {t['version']}, not {body.version}.",
            code="template_version_not_found",
        )
    kind = cast(Kind, t["kind"])
    _require_add(me, kind, team)
    copies = TemplateCopies(rt.db)
    # Any version: a copy follows its template across versions and takes a newer one through an update.
    live = await copies.live(source, template_id)
    if live is not None:
        held = TemplateCopyRow.model_validate(live)
        if await _record_exists(rt, kind, held.record_id):
            return ok({"copy": _copy_view(held), "created": False, "needs": []})
        await copies.removed(held.id)
    records = await _dependencies(rt, me, team, t, offered=offered, given=body.copies)
    name = body.name or str((t.get("body") or {}).get("name") or t["title"])
    if name.casefold() in await _names_in_use(rt, kind):
        raise _name_taken(kind, name, str(t["plugin"]["title"]))
    if kind == "agent":
        record_id = await _make_agent(rt, me, team, t, body)
    elif kind == "skill":
        try:
            record_id = await _make_skill(rt, me, team, t, body)
        except Conflict as e:
            if e.code != "name_taken":
                raise
            raise _name_taken(kind, name, str(t["plugin"]["title"])) from None
    elif kind == "guardrail":
        try:
            record_id = await _make_guardrail(rt, me, team, t, name)
        except Conflict as e:
            if e.code != "name_taken":
                raise
            raise _name_taken(kind, name, str(t["plugin"]["title"])) from None
    elif kind in tt.TYPE_KINDS:
        record_id = await tt.make(rt, me, kind, t, name)
    else:
        record_id = await _make_workflow(rt, me, t, body, records)
    row, made = await copies.add(
        team_id=team,
        kind=kind,
        record_id=record_id,
        source=source,
        template_id=template_id,
        version=int(t["version"]),
        by=me.actor,
        digest=t.get("digest"),
        record_digest=await _record_digest(rt, kind, record_id),
        base=_base_of(kind, t, record_id_body=(await _newest(rt, kind, record_id))[0] if kind in FIELDS else None),
    )
    if not made:
        # Another install of this version won the race: its copy stands, and the agent made here goes (a skill or
        # workflow draft made here stays as an unused draft of the team's).
        if kind == "agent":
            await registry(rt).delete(record_id)
        elif kind == "guardrail":
            await guardrails(rt).delete(record_id)
        return ok({"copy": _copy_view(row), "created": False, "needs": []})
    needs = _needs(t, body.knowledge_bases, body.model_alias)
    return ok({"copy": _copy_view(row), "created": True, "needs": needs}, status=201)


@resources.post("/plan", name="plan", tags=["resources"], response_model=Envelope[Plan])
async def plan_resources(rt: Rt, me: Me, body: PlanInput) -> JSONResponse:
    """The preview of Add selected: each ticked resource and each one it brings with it, the ones the team already
    holds (used as they are), the tools each uses, the bindings to fill, and anything the caller would be refused, in
    the order the adds run (document types and skills, then agents, then workflows). Nothing is made."""
    team = _team(me)
    offered = {f"{x['source']}:{x['id']}": x for x in await _templates(rt, team)}
    for r in body.resources:
        if r not in offered:
            source, template_id = resource_ref(r)
            raise TemplateNotFound(
                f"No template {template_id} from {source} for this team; its plugin may be off for it."
            )
    brought: dict[str, list[str]] = {r: [] for r in body.resources}
    queue = list(body.resources)
    held: dict[str, str] = {}
    held_rows: dict[str, TemplateCopyRow] = {}
    copies = await TemplateCopies(rt.db).of_team()
    documents: dict[str, str] | None = None
    while queue:
        r = queue.pop(0)
        t = offered.get(r)
        if t is None:
            continue
        if t["kind"] in KINDS:
            found = await _held_records(rt, [r])
            if r in found:
                held[r] = found[r]
                held_rows[r] = next(c for c in copies if c.record_id == found[r])
        elif t["kind"] == "document_type":
            documents = documents if documents is not None else await _held_documents(rt, me, team)
            if r in documents:
                held[r] = documents[r]
        if r in held:
            continue
        for dep in t["requires"].get("resources") or []:
            if dep not in brought:
                brought[dep] = []
                queue.append(dep)
            if r not in brought[dep] and dep not in body.resources:
                brought[dep].append(r)
    items: list[PlanItem] = []
    names: dict[str, set[str]] = {}
    for r in sorted(brought, key=lambda r: (ORDER.get(str((offered.get(r) or {}).get("kind")), 3), r)):
        t = offered.get(r)
        if t is None:
            continue
        kind = str(t["kind"])
        refusal: PlanRefusal | None = None
        if r not in held and kind in KINDS:
            try:
                _require_add(me, kind, team)
            except Forbidden as e:
                refusal = PlanRefusal.model_validate({"code": e.code, "message": e.message})
            else:
                names.setdefault(kind, await _names_in_use(rt, kind))
                if str(t["title"]).casefold() in names[kind]:
                    taken = _name_taken(kind, str(t["title"]), str(t["plugin"]["title"]))
                    refusal = PlanRefusal.model_validate(
                        {
                            "code": "name_taken",
                            "message": taken.message,
                            "suggestion": (taken.details or {})["suggestion"],
                        }
                    )
        items.append(
            PlanItem.model_validate(
                {
                    "resource": r,
                    "kind": kind,
                    "title": t["title"],
                    "service": SERVICES[kind],
                    "broughtBy": brought[r],
                    "held": _copy_view(held_rows[r]) if r in held_rows else None,
                    "heldRecordId": held.get(r),
                    "tools": list(t["requires"].get("tools") or []),
                    "bindings": [] if r in held else _needs(t, [], None),
                    "refusal": refusal,
                }
            )
        )
    ready = all(i.refusal is None for i in items)
    return ok(Plan(items=items, ready=ready).model_dump(by_alias=True))


# The fields a team's copy always keeps as its own, per kind: never part of an update and left out of the base.
BINDINGS: dict[str, tuple[str, ...]] = {
    "agent": ("name", "model", "collections"),
    "skill": ("name", "slug", "knowledgeBases"),
    # A guardrail's name is the record's, not a version field, so no version field is a binding.
    "guardrail": (),
}
# The kind's own field list, from its store: the fields an update merges (store/agent_registry.py SPEC_FIELDS,
# store/skills.py LABELS).
FIELDS: dict[str, tuple[str, ...]] = {
    "agent": SPEC_FIELDS,
    "skill": tuple(SKILL_LABELS),
    "guardrail": ("topics", "message", "scopes", "holdUntilChecked"),
}
FIELD_LABELS: dict[str, str] = {
    **SKILL_LABELS,
    "toolIds": "tools",
    "collections": "knowledge bases",
    "topics": "blocked topics",
    "message": "refusal message",
    "scopes": "topic scopes",
    "holdUntilChecked": "hold the answer until checked",
}
# A merge never loosens a guardrail: when both sides changed the topic list, the team keeps the topics it added beside
# the template's new ones.
STRICT: dict[str, dict[str, Strictness]] = {"guardrail": {"topics": "union"}}


def _base_of(kind: str, t: OfferedTemplate, *, record_id_body: Json | None) -> Json | None:
    """The base a new copy link stores: the agent or skill body as made, a type's template record without its name,
    and none for a workflow (compared whole, by digest)."""
    if record_id_body is not None:
        return copy_base(kind, record_id_body)
    if kind in tt.TYPE_KINDS:
        return {k: v for k, v in tt.body_of(kind, t).items() if k != "name"}
    return None


def copy_base(kind: str, body: Json) -> Json:
    """The base a copy link stores: the kind's body made from the template, with the binding fields left out and no
    choices applied."""
    held = BINDINGS.get(kind, ())
    return {k: v for k, v in body.items() if k not in held}


class UpdateExpect(In):
    # The template digest and the copy's record digest the person reviewed; a take whose either moved is 409.
    digest: str | None = None
    record_digest: str | None = None


class UpdateInput(In):
    # merge (the default) keeps the team's edits field by field; reset makes a new draft from the template and drops
    # them. Left out with `confirm`, the call is a reset: an older console's "take the template as it is".
    mode: Literal["merge", "reset"] | None = None
    # Per conflicting field, which value the update writes; a conflict left out keeps the team's.
    choices: dict[str, Literal["yours", "template"]] = Field(default_factory=dict[str, Literal["yours", "template"]])
    expect: UpdateExpect | None = None
    # For reset: the person saw the edits it drops.
    confirm: bool = False


class FieldReview(Out):
    field: str
    label: str
    # kept: only the team changed it; taken: only the template did; conflict: both did, the team's unless chosen.
    outcome: Literal["kept", "taken", "conflict"]
    yours: JsonValue = None
    template: JsonValue = None


class UpdateExpectView(Out):
    digest: str | None = None
    record_digest: str | None = None


class UpdateReview(Out):
    copy_: CopyRef = Field(alias="copy")
    # The version the copy was made from, and the one the app ships now.
    from_version: int
    to_version: int
    # Every field the update touches, in the store's order: kept, taken or a choice.
    fields: list[FieldReview] = Field(default_factory=list[FieldReview])
    # The copy's newest version is an unpublished draft, which the update merges into (counted as the team's).
    draft_open: bool = False
    # What the take names back, so a template or copy that moved since this review is refused.
    expect: UpdateExpectView = Field(default_factory=UpdateExpectView)
    # For older consoles: the fields the template changes, and the fields the team changed since the copy was made.
    changes: list[str]
    edits: list[str]
    # True once the update was taken; `version` is the draft it made, None when nothing needed saving.
    taken: bool = False
    version: int | None = None


class CopyDetached(ApiError):
    status = 409
    code = "detached"


async def _newest(rt: Runtime, kind: str, record_id: str) -> tuple[Json, bool]:
    """The copy's newest body and whether that version is an unpublished draft."""
    if kind == "agent":
        v = (await registry(rt).versions(record_id))[0]
        return v.spec, v.published_at is None
    if kind == "guardrail":
        held = (await guardrails(rt).versions(record_id))[0]
        return held.config, held.published_at is None
    skill = (await skills(rt).versions(record_id))[0]
    return skill.content, skill.published_at is None


async def _newest_type(rt: Runtime, kind: str, record_id: str) -> tuple[Json, bool]:
    return await tt.newest(rt, kind, record_id)


async def _template_body(rt: Runtime, team: str, kind: str, t: OfferedTemplate, yours: Json) -> Json:
    """The template's body now, made through the kind's create checks, with the copy's bindings in place."""
    if kind == "agent":
        wanted, loading = list(t["requires"]["tools"]), await _loading_needed(rt, t)
        try:
            tools = await agent_routes.checked_tools(rt, wanted, loading)
        except ValidationFailed as e:
            # The add check's refusal, as the update's 422: the request is well formed, and the template asks for a
            # tool the team cannot call (a plugin off for it, or one no longer offered). Nothing is saved.
            known = {x["id"] for x in await known_tools(rt, fresh=True)}
            missing = [x for x in wanted if x not in known and x not in loading] or wanted
            raise Unprocessable(
                f"{t['title']} version {t['version']} needs tools your team cannot call: {', '.join(missing)}. Turn on "
                "the app that brings them, then take the update.",
                code="tool_not_available",
                details={"tools": missing},
            ) from e
        model, bases = str(yours.get("model") or ""), list(cast(list[str], yours.get("collections") or []))
        return _spec_of(t, str(yours["name"]), model, tools, bases)
    if kind == "guardrail":
        return cast(Json, _guardrail_config(t))
    bases = list(cast(list[str], yours.get("knowledgeBases") or []))
    return await _skill_content(rt, team, t, str(yours.get("name") or t["title"]), bases)


async def _legacy_base(rt: Runtime, kind: str, record_id: str, row: TemplateCopyRow) -> Json | None:
    """A link made before bases were kept: the record's version whose digest the link names is the copy as made, when
    it still exists; otherwise None, and every difference is a choice kept as the team's."""
    if kind == "agent":
        versions = await registry(rt).versions(record_id)
        found = next((v.spec for v in versions if v.digest == row.record_digest), None)
        return copy_base(kind, found) if found is not None else None
    held = next((v.content for v in await skills(rt).versions(record_id) if v.digest == row.record_digest), None)
    return copy_base(kind, held) if held is not None else None


def _labelled(outcomes: list[FieldOutcome]) -> JsonList:
    return [
        {"field": o.field, "label": FIELD_LABELS.get(o.field) or tt.label(o.field, o.yours, o.template),
         "outcome": o.outcome, "yours": o.yours, "template": o.template}
        for o in outcomes
    ]  # fmt: skip


async def _review(
    rt: Runtime, me: Principal, team: str, resource: str, record_id: str
) -> tuple[TemplateCopyRow, OfferedTemplate, Json, list[FieldOutcome], Json | None]:
    """The copy's row, its template now, the review of taking it, the merge's outcomes, and the template's body now
    (for an agent or skill). 409 `detached` for a copy the team made its own."""
    source, template_id = resource_ref(resource)
    offered = {f"{x['source']}:{x['id']}": x for x in await _templates(rt, team)}
    t = _template(offered, source, template_id)
    kind = cast(Kind, t["kind"])
    row = await TemplateCopies(rt.db).of_record(kind, record_id)
    if row is None or row.source != source or row.template_id != template_id:
        raise NotFound(f"{record_id} is not the team's copy of {resource}.")
    if row.detached_at:
        raise CopyDetached(
            f"Your team detached its copy of {t['title']}, so it takes no updates. Add the template again under "
            "another name for a fresh copy.",
        )
    require_builder(me, area=AREAS[kind], team_id=team, action="edit", what=f"the team's copy of {t['title']}")
    record_digest = await _record_digest(rt, kind, record_id)
    outcomes: list[FieldOutcome]
    template_body: Json | None = None
    draft_open = False
    if kind in FIELDS:
        yours, draft_open = await _newest(rt, kind, record_id)
        template_body = await _template_body(rt, team, kind, t, yours)
        base = row.base
        if base is None:
            base = await _legacy_base(rt, kind, record_id, row)
        fields = [f for f in FIELDS[kind] if f in template_body or (base is not None and f in base)]
        outcomes = merge(base, yours, template_body, fields, bindings=BINDINGS[kind], strict=STRICT.get(kind))
    elif kind in tt.TYPE_KINDS:
        yours, draft_open = await _newest_type(rt, kind, record_id)
        template_body = tt.body_of(kind, t)
        base = row.base
        keys = tt.order(kind, yours, template_body, base)
        outcomes = merge(tt.flat(kind, base), tt.flat(kind, yours) or {}, tt.flat(kind, template_body) or {}, keys)
    else:
        # A workflow's body is pointed at the team's copies, so it compares by digest as a whole definition.
        edited = row.record_digest != record_digest
        changed = row.digest != t.get("digest")
        outcomes = [FieldOutcome("definition", "conflict" if edited else "taken", None, None)] if changed else []
    review: Json = {
        "copy": _copy_view(row),
        "fromVersion": row.version,
        "toVersion": int(t["version"]),
        "fields": _labelled(outcomes),
        "draftOpen": draft_open,
        "expect": {"digest": t.get("digest"), "recordDigest": record_digest},
        "changes": [o.field for o in outcomes if o.outcome != "kept"],
        "edits": [o.field for o in outcomes if o.outcome != "taken"],
    }
    return row, t, review, outcomes, template_body


@resources.get("/{resource}/copies/{copy}/update", response_model=Envelope[UpdateReview])
async def review_update(rt: Rt, me: Me, resource: str, copy: str) -> JSONResponse:
    """Review update: field by field, what taking the app's current template does to the team's copy (`copy` is the
    copy's record id): the team's edits kept, the template's changes taken, and the fields both changed, which keep the
    team's value unless the person chooses. 409 `detached` for a copy the team made its own."""
    team = _team(me)
    _, _, review, _, _ = await _review(rt, me, team, resource, copy)
    return ok(UpdateReview.model_validate(review).model_dump(by_alias=True))


async def _read_base(rt: Runtime, kind: str, record_id: str) -> tuple[int, str] | None:
    """The newest version of an agent or a skill and its digest, read before the copy's body is, so the save that
    follows names what it was built from and another builder's save in between is refused, never written over.
    Guardrails and the case and task types have no such compare in their stores yet."""
    if kind == "skill":
        newest = (await skills(rt).versions(record_id))[0]
        return newest.version, newest.digest
    if kind == "agent":
        row = await registry(rt).row(record_id)
        return row.version, (await registry(rt).version(record_id, row.version)).digest
    return None


async def _save(
    rt: Runtime, me: Principal, kind: str, record_id: str, body: Json, *, note: str, base: tuple[int, str] | None = None
) -> int:
    """One draft through the kind's own save: an open draft is merged into, a published version or a draft a publish
    request names is never rewritten (the save opens the next version)."""
    if kind == "agent":
        return await registry(rt).save(record_id, body, by=me.actor, note=note, base=base)
    if kind == "guardrail":
        checked = check_guardrail("blocked_topics", body)
        return await guardrails(rt).save_draft(record_id, checked, by=me.actor, note=note)
    return await skills(rt).save_draft(record_id, body, by=me.actor, note=note, base=base)


@resources.post("/{resource}/copies/{copy}/update", response_model=Envelope[UpdateReview])
async def take_update(rt: Rt, me: Me, resource: str, copy: str, body: UpdateInput) -> JSONResponse:
    """Take update. `merge` (the default) saves one draft that keeps every field the team edited, takes every field
    only the template changed, and writes the template's value on a conflict only where `choices` says so; `reset`
    makes the draft from the template as it is, after `confirm` (409 `copy_edited` listing the edits it drops). What
    runs keeps running until the draft passes its publish review. 409 `update_stale` when the template or the copy
    moved since the review `expect` names, and nothing is saved; 409 `stale_base` when another builder saved the
    agent's or skill's draft after it was read, and nothing is saved; 409 `detached` for a copy the team made its
    own; 422 `tool_not_available`, naming the tools, when the template needs one the team cannot call."""
    team = _team(me)
    row, t, review, outcomes, template_body = await _review(rt, me, team, resource, copy)
    mode = body.mode or ("reset" if body.confirm else "merge")
    expect = cast(Json, review["expect"])
    if body.expect is not None and (
        body.expect.digest != expect["digest"] or body.expect.record_digest != expect["recordDigest"]
    ):
        raise Conflict(
            f"{t['title']} changed since you reviewed this update. Review it again before taking it.",
            code="update_stale",
        )
    kept = [o.field for o in outcomes if o.outcome != "taken"]
    if mode == "reset" and kept and not body.confirm:
        raise Conflict(
            f"Your team changed {t['title']} since adding it ({', '.join(kept)}). Resetting makes a new draft from the "
            "app's template, without those changes. Confirm to reset.",
            code="copy_edited",
            details=review,
        )
    kind = str(t["kind"])
    choices: dict[str, Choice] = (
        {o.field: "template" for o in outcomes if o.outcome != "taken"} if mode == "reset" else dict(body.choices)
    )
    taken = [o.field for o in outcomes if o.outcome == "taken"]
    chosen = [o.field for o in outcomes if o.outcome == "conflict" and choices.get(o.field) == "template"]
    note = (
        f"Update from {t['plugin']['title']}, template version {t['version']}: "
        f"kept {', '.join(o.field for o in outcomes if o.outcome == 'kept') or 'none'}; "
        f"taken {', '.join(taken) or 'none'}; chosen from the template {', '.join(chosen) or 'none'}"
    )
    version: int | None = None
    base: Json | None = None
    if kind in FIELDS:
        assert template_body is not None
        read_from = await _read_base(rt, kind, copy)
        yours, _ = await _newest(rt, kind, copy)
        # A reset is the template's body with the copy's bindings, dropping every edit the team made.
        merged = template_body if mode == "reset" else apply(yours, outcomes, choices)
        if kind == "guardrail":
            merged = cast(Json, check_guardrail("blocked_topics", merged))
        if merged != yours:
            version = await _save(rt, me, kind, copy, merged, note=note, base=read_from)
        base = copy_base(kind, template_body)
    elif kind in tt.TYPE_KINDS:
        assert template_body is not None
        yours, _ = await tt.newest(rt, kind, copy)
        keys = tt.order(kind, yours, template_body, row.base)
        mine = tt.flat(kind, yours) or {}
        merged = tt.flat(kind, template_body) or {} if mode == "reset" else apply(mine, outcomes, choices)
        if merged != mine:
            version = await tt.save(rt, me, kind, copy, tt.unflat(kind, merged, keys, str(yours["name"])))
        base = {k: v for k, v in template_body.items() if k != "name"}
    elif taken or chosen:
        held = await definitions(rt).row(copy, team=current_team())
        assert held is not None
        offered = {f"{x['source']}:{x['id']}": x for x in await _templates(rt, team)}
        records = await _dependencies(rt, me, team, t, offered=offered, given={})
        definition = _pointed(dict(t.get("body") or {}), records)
        definition["id"], definition["name"] = copy, held.name
        answer = await create_definition(rt, me, DefinitionInput(definition=definition))
        version = cast(int | None, json.loads(bytes(answer.body))["data"].get("version"))
    # A workflow conflict kept as the team's moves the link to the new version and leaves its record digest, so the
    # team's edit still reads as edited and the same update is not offered again.
    saved = version is not None or kind in FIELDS or kind in tt.TYPE_KINDS
    await TemplateCopies(rt.db).updated(
        row.id,
        version=int(t["version"]),
        digest=t.get("digest"),
        record_digest=await _record_digest(rt, kind, copy) if saved else row.record_digest,
        base=base,
    )
    refreshed = await TemplateCopies(rt.db).of_record(cast(Kind, kind), copy)
    out = review | {"copy": _copy_view(refreshed or row), "taken": True, "version": version}
    return ok(UpdateReview.model_validate(out).model_dump(by_alias=True))


@resources.post("/{resource}/copies/{copy}/detach", response_model=Envelope[CopyRef])
async def detach_copy(rt: Rt, me: Me, _: Tx, resource: str, copy: str) -> JSONResponse:
    """Detach: the team's copy becomes its own record, offered no update or reset again, and the template is offered
    for a fresh copy. Its versions are unchanged. A second call answers the same copy. 404 when `copy` is not the
    team's copy of `resource`."""
    team = _team(me)
    source, template_id = resource_ref(resource)
    copies = TemplateCopies(rt.db)
    row = None
    for kind in COPY_KINDS:
        row = await copies.of_record(kind, copy)
        if row is not None:
            break
    if row is None or row.source != source or row.template_id != template_id:
        raise NotFound(f"{copy} is not the team's copy of {resource}.")
    kind = row.kind
    require_builder(me, area=AREAS[kind], team_id=team, action="edit", what="the team's copy")
    detached = await copies.detach(row.id, by=me.actor)
    return ok(_copy_view(detached))


__all__ = ["resource_ref"]


def _searched(t: Json) -> str:
    """What the list's `search` matches: the template's title and its plugin's title."""
    plugin = t.get("plugin")
    return f"{t.get('title', '')} {plugin.get('title', '') if isinstance(plugin, dict) else ''}"
