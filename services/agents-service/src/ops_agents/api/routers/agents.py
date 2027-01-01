"""/v1/agents: the console's agents contract (apps/console/src/lib/api/contract.ts, `agents`) over the registry.

Rows are the console's `Agent`; versions its `AgentVersion`; a publish request answers with its `Review`. Bulk routes
are not served.

A route that only reads and writes this service's database answers in one request transaction (`Tx`): the versions, the
recent runs and the delete. The others take none, so no connection is held while another party answers: an agent's
reply names its stale grants from tools-service's directory (list, create, read, change, restore, pause) and its owner
and sponsor from platform-service, the read names its team there, the publish preview and publish read the team's
publish policy there and ask models-service for the aliases, and the test, eval and job routes run the model.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated, Final, Literal, TypeAlias, cast

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import JSONResponse, Response
from pydantic import Field, model_validator

from ops_access import can, require_provisioner
from ops_agents.activities.agent_limits import limits_of
from ops_agents.app import agent_brief
from ops_agents.app.evals import parse_cases, run_eval
from ops_agents.domain.evals import TRIGGER_CLI, TRIGGER_MANUAL
from ops_identity.fastapi import Tx
from ops_service_kit import narrow
from ops_service_kit.errors import Conflict, NotFound, Unprocessable, ValidationFailed
from ops_service_kit.http import Envelope, In, Json, JsonList, JsonValue, ListResult, Out
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.listing import ListQuery
from ops_service_kit.logging import get_logger
from ops_service_kit.names import Name
from ops_store import isolation

from ...app.skill_content import Problem, blocker_of
from ...store.agent_registry import AgentRow, digest_of, name_in
from ...store.graphs import StoredThread
from ...store.template_copies import TemplateCopies
from ...store.versioned import refuse_stale
from ...store.widget_deployments import WidgetDeployments
from .. import eval_gate, owner_gate, publish_reviews
from ..account_names import require_team_accounts
from ..agent_governance import checked_changes, governance_of, governance_view, starting_people
from ..agent_registry import (
    GUARDRAILS,
    UNREADABLE,
    AgentView,
    ServedAgent,
    WorkflowUse,
    a_day_ago,
    agent_review_body,
    agent_view,
    build_agent,
    publish_and_serve,
    published_settings,
    refuse_new_turns,
    registry,
    rejected_versions,
    require_newest_draft,
    review_view,
    serve,
    settings_unreadable,
    take_down,
    tasks_24h,
    version_state,
)
from ..agent_test import one_test_turn
from ..auth import (
    Principal,
    caller,
    caller_in,
    caller_of,
    maker,
    person_email,
    principal,
    reader_of,
    require_builder,
)
from ..chat_threads import may_read_thread
from ..child_runs import engine_workflows, refusal, team_workflows
from ..deps import Runtime, runtime
from ..envelope import ok
from ..eval_runs import judge_for, prices_of, run_saved, version_turn
from ..model_aliases import chat_aliases, check_temperature_range
from ..publish_policy import Decision, decide, team_document
from ..review_sla import sla_hours
from ..rights import rights
from ..run_person import asked_by
from ..runs import graph_store
from ..schemas import (
    Agent,
    AgentEvalRun,
    AgentPrompt,
    AgentPublishCheck,
    AgentRun,
    AgentTestTurn,
    AgentVersion,
    EvalRunRecord,
    GovernanceIn,
    PublishDecisionFields,
    PublishReview,
)
from ..skills import pin_problems as skill_pin_problems
from ..team_names import team_name
from ..timers import arm_job, store_of
from ..workflow_registry import registry as workflow_registry
from .tool_catalog import ToolRows, held_loading, known_tools
from .tool_catalog import directory_if_read as _directory

log = get_logger("ops_agents.agents")

# The provisioning service reaches list, read, create, change and delete with a team-scoped token; every other
# route takes a person or an API key (`Me`).
router = APIRouter(prefix="/v1/agents", dependencies=[Depends(caller_in("agents"))])
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(principal)]  # noqa: UP040
Cl: TypeAlias = Annotated[Principal, Depends(caller)]  # noqa: UP040
# The caller named as the person a service's call acts for (tools-service's draft_agent), so the draft names them.
Mk: TypeAlias = Annotated[Principal, Depends(maker)]  # noqa: UP040
Reader: TypeAlias = Annotated[Principal, Depends(reader_of("agents"))]  # noqa: UP040

Channel = Literal["voice", "chat", "email", "api"]


class Guardrails(In):
    redact_pii: bool = True
    # Empty (None) is no cap; a number caps each turn. No ceiling: a real agent may need many.
    max_tool_calls_per_turn: int | None = Field(default=None, ge=1)
    # Empty here means the platform default of 50 model calls, never unlimited.
    max_model_calls_per_turn: int | None = Field(default=None, ge=1)
    # Per conversation: empty means the platform default (200 model calls, 5.00 cost), never unlimited.
    max_model_calls_per_conversation: int | None = Field(default=None, ge=1)
    max_cost_per_conversation: float | None = Field(default=None, gt=0)
    when_unsure: Literal["handoff", "ask", "decline"] = "handoff"
    blocked_topics: list[str] = Field(default_factory=list[str])


class AgentInput(In):
    """A new agent: its whole spec document (docs/design/agents-v2/agent-spec-file.md), checked as a spec save checks
    it; or a name and a role with the fields beside them."""

    spec: dict[str, JsonValue] | None = None
    name: Name | None = None
    role: str | None = Field(default=None, min_length=1, max_length=400)
    # A models-service alias; empty runs the agent on the runtime's alias.
    model: str = ""
    channels: list[Channel] = Field(default_factory=lambda: ["chat"])
    instructions: str | None = None
    # Set by the provisioning service only; a person sending either is refused.
    template_id: str | None = Field(default=None, min_length=1, max_length=120)
    protection: Literal["system", "managed"] | None = None

    @model_validator(mode="after")
    def _one_shape(self) -> AgentInput:
        if self.spec is not None and (self.name or self.role or self.model or self.instructions):
            raise ValueError("Send the spec alone; its name and role are in the document.")
        if self.spec is None and not (self.name and self.role):
            raise ValueError("Send a spec, or a name and a role.")
        return self


class GuardrailPinInput(In):
    guardrail_id: str
    # None or 0 on a new pin takes the published version.
    version: int | None = None
    # Off: saved on the version and never checked; callers cannot override it per chat or run.
    enabled: bool = True


class WidgetPinInput(In):
    widget_id: str
    version: int | None = None


class AgentPatch(In):
    # The copy the change was made on: the agent's `version` and `digest` as last read. A save from an older copy is
    # refused (409 `stale_base`), so it never writes over a grant or an edit saved in between.
    base_version: int
    base_digest: str
    name: Name | None = None
    note: str | None = None
    # Set by the provisioning service only.
    template_id: str | None = Field(default=None, min_length=1, max_length=120)
    protection: Literal["system", "managed"] | None = None
    # What the agent does is saved with PUT /v1/agents/{id}/spec. These fields are named so a caller still sending
    # them is answered 422 `use_spec` naming each, rather than a validation error on a field it cannot see.
    role: JsonValue = None
    model: JsonValue = None
    channels: JsonValue = None
    instructions: JsonValue = None
    tool_ids: JsonValue = None
    collections: JsonValue = None
    all_team_knowledge_bases: JsonValue = None
    skill_menu: JsonValue = None
    accounts: JsonValue = None
    guardrails: JsonValue = None
    guardrail_pins: JsonValue = None
    limits: JsonValue = None
    widget_pins: JsonValue = None
    widgets: JsonValue = None
    memory: JsonValue = None
    brief: JsonValue = None
    prompt_mode: JsonValue = None
    patterns: JsonValue = None
    tools: JsonValue = None
    model_settings: JsonValue = None


# The fields a PATCH still saves; every other one belongs to the spec.
_PATCHABLE: Final = frozenset({"base_version", "base_digest", "name", "note", "template_id", "protection"})


class PublishRequestInput(In):
    version: int
    note: str = ""
    # A withdrawn request of this agent that this one sends again.
    follows: str | None = None


class PausedInput(In):
    paused: bool


class TestInput(In):
    # No run-as: a test runs as the person testing (there is no Run as), so a field naming someone else
    # would be accepted and ignored.
    message: str = Field(min_length=1)


class EvalCheckInput(In):
    type: str
    tool: str | None = None
    text: str | None = None
    # What a `judge` check asks of the reply, in words; required for that type (422 rubric_required).
    rubric: str | None = None
    # The checks for the new behaviour (domain/evals.py): output_matches' fields, mode_in's modes, pauses_for's kind,
    # hands_to's agent, and within's limits.
    fields: dict[str, JsonValue] | None = None
    modes: list[Literal["direct", "plan", "helpers", "sandbox"]] | None = None
    kind: Literal["approval", "question", "plan_review"] | None = None
    agent: str | None = None
    max_cost_usd: float | None = None
    max_seconds: float | None = None


class EvalCaseContextInput(In):
    collections: list[str] = Field(default_factory=list[str])


class EvalCaseInput(In):
    name: Name
    input: str
    context: EvalCaseContextInput | None = None
    checks: list[EvalCheckInput] = Field(default_factory=list[EvalCheckInput])


class EvalRunInput(In):
    # Empty is 422 from the use case, not Pydantic 400.
    # Omitted: run the cases saved on the agent and keep the run. Given: score these and keep nothing.
    cases: list[EvalCaseInput] | None = None
    # What started a kept run: manual (the default) or cli. Anything else is 422 from the route, not Pydantic's 400.
    trigger: str | None = None


class JobInput(In):
    message: str = "Review held wires."
    due_at: str | None = None
    key: str = "job"


class JobArmed(Out):
    """What arming a job answers: the thread, the key, and whichever of the timer or the started run applies."""

    thread_id: str
    key: str
    duplicate: bool | None = None
    timer_id: str | None = None
    armed: bool | None = None
    status: str | None = None
    run_id: str | None = None


async def _offered(rt: Runtime, directory: ToolRows | None) -> set[str] | None:
    """The tool ids offered: the directory's rows and the tenant's published workflows and agents (local reads);
    None when `directory` is None (tools-service could not answer)."""
    if directory is None:
        return None
    return {t["id"] for t in await known_tools(rt, listed=directory)}


def stale_tool_ids(tool_ids: list[str], offered: set[str] | None) -> list[str]:
    """Granted ids the directory no longer offers (unpublished, hidden, drifted or deleted). `workflow:` grants are
    judged by the workflow runner. Unknown when tools-service cannot answer: an agent page should not fail on it, so
    nothing is reported stale then."""
    if offered is None:
        return []
    return [t for t in tool_ids if not t.startswith(("workflow:", "agent:")) and t not in offered]


def _agent_nodes(definition: Json) -> list[Json]:
    """The agents a published v1 definition pins: each `agent_turn` node's snapshotted definition."""
    nodes = cast(list[Json], definition.get("nodes") or [])
    return [cast(Json, cast(Json, n["config"])["agent"]) for n in nodes if n.get("kind") == "agent_turn"]


async def used_in_all(rt: Runtime) -> dict[str, list[WorkflowUse]]:
    """By agent id, the workflows that run it: its own one-step workflow once published (`agent:<id>`, the one its
    deployments go through), v1 workflows whose published version pins it (at the version pinned then), drafts naming
    its slug, and v2 workflows whose latest version has an agent step on it, which runs the agent's published version.
    The agent page's Settings and Deployments tabs both read this list, so they agree on where the agent runs."""
    agents = await registry(rt).rows()
    by_slug = {r.slug: r for r in agents}
    published = {r.id: r.published_version for r in agents}
    out: dict[str, list[WorkflowUse]] = {}
    for r in agents:
        if r.published_version is not None:
            use: WorkflowUse = {
                "workflowId": f"agent:{r.id}",
                "workflowName": "Its own one-step workflow",
                "pinnedVersion": r.published_version,
                "status": "paused" if r.paused else "live",
                # Publishes with the agent, so it is never behind, never republished by hand, and deleting the agent
                # takes it too: callers leave it out of those (and workflowIds lists only other workflows).
                "own": True,
            }
            out.setdefault(r.id, []).append(use)

    def add(
        agent_id: str, workflow_id: str, name: str, version: int | None, status: str, *, channel: str | None = None
    ) -> None:
        if version is None or any(u["workflowId"] == workflow_id for u in out.get(agent_id, [])):
            return
        use: WorkflowUse = {
            "workflowId": workflow_id,
            "workflowName": name,
            "pinnedVersion": int(version),
            "status": status,
        }
        if channel:
            use["channel"] = channel
        out.setdefault(agent_id, []).append(use)

    assert rt.graph_store is not None
    for w in await workflow_registry(rt).rows():
        if w.status == "deleted":
            continue
        status = "paused" if w.status == "paused" else "live" if w.published_version is not None else "draft"
        if w.published_version is not None:
            v = await rt.graph_store.version(w.id, w.published_version)
            for a in _agent_nodes(v.definition if v else {}):
                add(str(a["id"]), w.id, w.name, int(cast(int | str | float, a["version"])), status)
        graph = w.draft or {}
        for node in cast(list[Json], graph.get("nodes") or []):
            data = cast(Json, node.get("data") or {})
            if (slug := data.get("agentSlug")) and (row := by_slug.get(str(slug))):
                add(row.id, w.id, w.name, published.get(row.id), "draft" if status == "draft" else status)
    for d in await engine_workflows(rt):
        definition = cast(Json, d["definition"] or {})
        nodes = cast(list[Json], definition.get("nodes") or [])
        channel = "email" if any(n.get("type") == "ops.trigger.email" for n in nodes) else None
        for node in nodes:
            params = cast(Json, node.get("parameters") or {})
            if node.get("type") == "ops.ai.agent" and (aid := str(params.get("agent") or "")):
                add(aid, d["workflow_id"], d["name"], published.get(aid), "live", channel=channel)
    return out


async def _view(rt: Runtime, me: Principal, agent_id: str) -> AgentView:
    """The agent's reply; tools-service and platform-service are asked here, with nothing open."""
    directory = await _directory(rt)
    view, row = await _read(rt, agent_id, directory)
    view["governance"] = await governance_of(rt, me, row, view["toolIds"], directory)
    return view


async def _read(rt: Runtime, agent_id: str, directory: ToolRows | None) -> tuple[AgentView, AgentRow]:
    """The agent's reply from this service's rows, without its `governance`, and its row: a read that holds one
    transaction asks tools-service for `directory` before it and platform-service for the people after.

    Raises:
        Conflict: `agent_unreadable` when its newest version's settings cannot be read.
    """
    reg = registry(rt)
    row = await reg.row(agent_id)
    tasks = (await tasks_24h(rt)).get(agent_id, 0)
    offered, uses = await _offered(rt, directory), (await used_in_all(rt)).get(agent_id, [])
    try:
        spec = (await reg.version(agent_id, row.version)).spec
        # The reply is built from the same keys a listed page row carries (`_decorated` reads both).
        view = _decorated({**row.model_dump(), "spec": spec, "tasks_24h": tasks}, offered, uses)
    except UNREADABLE as e:
        raise settings_unreadable(agent_id, row.version, e, which="newest") from None
    # The install's cap, shown while the agent sets none of its own; read only, never part of a save.
    view["tools"]["discoveryCapDefault"] = rt.catalog.max_builtin_calls
    # What a save names with `version` as the copy it was made on; computed as the registry compares it.
    view["digest"] = digest_of(spec)
    return view, row


def _decorated(row: Json, offered: set[str] | None, uses: list[WorkflowUse]) -> AgentView:
    """An agent's reply from its row joined to its newest version's `spec` and its `tasks_24h`."""
    view = agent_view(row, cast(Json, row["spec"]), int(cast(int | str | float, row["tasks_24h"])))
    view["staleToolIds"] = stale_tool_ids(view["toolIds"], offered)
    view["usedIn"] = sorted(uses, key=lambda u: u["workflowName"])
    view["workflowIds"] = sorted({u["workflowId"] for u in uses if not u.get("own")})
    view["templateId"], view["protection"] = row.get("template_id"), row.get("protection")
    return view


def _listed(row: Json, offered: set[str] | None, uses: list[WorkflowUse]) -> AgentView:
    """`_decorated` for one row of a page. An agent whose settings cannot be read is listed by its name or slug with
    nothing else of them, so the page still shows every other agent; its own page says what is wrong."""
    try:
        return _decorated(row, offered, uses)
    except UNREADABLE as e:
        # The kind of error only: its text can quote the agent's settings.
        log.warning("agent_settings_unreadable", agent=row["id"], version=row["version"], error=type(e).__name__)
        known: Json = {"name": name_in(row["spec"], str(row["slug"])), "role": "", "model": ""}
        return _decorated({**row, "spec": known}, offered, uses)


async def require_known_alias(rt: Runtime, alias: str) -> None:
    """Refuses a publish whose agent names an alias models-service does not serve; an empty alias uses the runtime's."""
    if not alias:
        return
    assert rt.model_aliases is not None
    known = await chat_aliases(rt.model_aliases)
    if alias not in known:
        raise Unprocessable(
            f"Model alias {alias} is not one models-service serves. Aliases: {', '.join(sorted(known))}.",
            code="unknown_model_alias",
        )


@router.get("", name="list", tags=["agents"], response_model=Envelope[ListResult[Agent]])
async def list_agents(
    *,
    rt: Rt,
    me: Reader,
    q: ListQuery,
    availability: Annotated[list[str] | None, Query()] = None,
    team_id: Annotated[list[str] | None, Query(alias="teamId")] = None,
) -> JSONResponse:
    """One page of the team's agents on the shared list contract, by name: `search` matches the name, role and slug;
    `sortBy` is one of name, updatedAt, tasks24h, version, teamId and availability; the filters `availability`,
    `teamId` and `templateId` narrow the page, and the first two are counted in `facets`."""
    # Read from `q.filters`; declared so the document and the SDKs name them.
    del availability, team_id
    directory = await _directory(rt)
    async with isolation.request_transaction():
        listed = await registry(rt).page(q, since=a_day_ago())
        offered = await _offered(rt, directory) if listed["data"] else None
        used = await used_in_all(rt) if listed["data"] else {}
    views: list[AgentView] = []
    for r in listed["data"]:
        view = _listed(r, offered, used.get(str(r["id"]), []))
        # The people as the row holds them: platform-service is not asked per row.
        view["governance"] = governance_view(me, r, view["toolIds"], directory, None)
        views.append(view)
    return ok({**listed, "data": views})


async def changeable(rt: Runtime, me: Principal, agent_id: str, action: str) -> AgentRow:
    """The agent's row once the caller may change it (auth.require_builder: the roles grid, in the team that owns it or,
    for one no team owns, the team the request acts in)."""
    row = await registry(rt).row(agent_id)
    require_builder(
        me,
        area="agents",
        team_id=row.team_id,
        action=action,
        what=f"agent {row.slug}",
        protection=row.protection,
    )
    return row


@router.post("", name="create", tags=["agents"], response_model=Envelope[Agent], status_code=201)
async def create_agent(rt: Rt, me: Mk, body: AgentInput) -> JSONResponse:
    """Creates a draft at version 1. With `spec`, the document is checked as a spec save checks it: 422 `spec_invalid`
    naming each broken rule, 503 `dependency_unavailable` when a lookup cannot answer, and nothing is created. The
    person creating it is its owner when they are an active member of the team, and the team's admin its sponsor when
    the team has exactly one; neither is set when who is in the team cannot be read."""
    if not me.team_id:
        # A dev session naming no team acts across teams; an agent belongs to exactly one.
        raise ValidationFailed(
            "Choose a team with the X-Team-Id header; an agent belongs to one team.", code="team_required"
        )
    require_builder(me, area="agents", team_id=me.team_id, action="create", what="an agent")
    if body.template_id is not None or body.protection is not None:
        require_provisioner(caller_of(me), "agents")
    if body.spec is not None:
        from .agent_spec import stored_for_new  # noqa: PLC0415 - agent_spec imports this module's changeable

        stored = await stored_for_new(rt, me, me.team_id, body.spec)
        owner, sponsor = await starting_people(rt, me, me.team_id)
        aid = await registry(rt).create(
            stored,
            by=me.email,
            team_id=me.team_id,
            template_id=body.template_id,
            protection=body.protection,
            owner=owner,
            sponsor=sponsor,
        )
        return ok(await _view(rt, me, aid), status=201)
    spec: Json = {
        "name": body.name,
        "role": body.role,
        "model": body.model,
        "channels": [*body.channels],
        "instructions": body.instructions or f"You are {body.name}. {body.role}",
        "toolIds": [],
        "collections": [],
        "suggestions": [],
        "guardrails": GUARDRAILS,
    }
    owner, sponsor = await starting_people(rt, me, me.team_id)
    aid = await registry(rt).create(
        spec,
        by=me.email,
        team_id=me.team_id,
        template_id=body.template_id,
        protection=body.protection,
        owner=owner,
        sponsor=sponsor,
    )
    return ok(await _view(rt, me, aid), status=201)


@router.get("/{agent_id}", name="get", tags=["agents"], response_model=Envelope[Agent])
async def get_agent(rt: Rt, me: Reader, agent_id: str) -> JSONResponse:
    directory = await _directory(rt)
    async with isolation.request_transaction():
        view, row = await _read(rt, agent_id, directory)
        rights_of = await rights(lambda action: changeable(rt, me, agent_id, action))
    # platform-service names the people and the team with nothing open.
    view["governance"] = await governance_of(rt, me, row, view["toolIds"], directory)
    return ok({**view, **await team_name(rt, cast(str | None, view.get("teamId"))), **rights_of})


@router.patch("/{agent_id}", name="update", tags=["agents"], response_model=Envelope[Agent])
async def update_agent(rt: Rt, me: Cl, agent_id: str, body: AgentPatch) -> JSONResponse:
    """Renames the agent's draft, and lets the provisioning service record where an installed agent came from. What
    the agent does is saved with PUT /v1/agents/{id}/spec: a behaviour field here is refused with 422 `use_spec`
    naming each one, and nothing is saved.

    409 `stale_base` when `baseVersion` and `baseDigest` are not the newest copy (its details name who saved it and
    when): read the agent again and repeat the change."""
    reg = registry(rt)
    # Who may edit is answered before what the body holds: a viewer gets 403, never a hint about the spec route.
    row = await changeable(rt, me, agent_id, "edit")
    moved = [str(AgentPatch.model_fields[f].alias or f) for f in sorted(body.model_fields_set - _PATCHABLE)]
    if moved:
        raise Unprocessable(
            f"Save {', '.join(moved)} with PUT /v1/agents/{agent_id}/spec, from the spec you read.",
            code="use_spec",
            details={"fields": cast(list[JsonValue], moved)},
        )
    if body.template_id is not None or body.protection is not None:
        require_provisioner(caller_of(me), "agents")
    newest = await reg.version(agent_id, row.version)
    spec: Json = dict(newest.spec)
    read = (row.version, digest_of(spec))
    refuse_stale((body.base_version, body.base_digest), *read, saved_by=newest.saved_by, saved_at=newest.saved_at)
    if body.name is not None and body.name != spec.get("name"):
        # The spec read next gives this name: export takes a stored key that changed since the document was written.
        await reg.save(agent_id, {**spec, "name": body.name}, by=me.email, note=body.note or "", base=read)
    await reg.set_template(agent_id, template_id=body.template_id, protection=body.protection)
    return ok(await _view(rt, me, agent_id))


@router.put("/{agent_id}/governance", name="set_governance", tags=["agents"], response_model=Envelope[Agent])
async def set_governance(rt: Rt, me: Me, agent_id: str, body: GovernanceIn) -> JSONResponse:
    """Sets the agent's owner, sponsor or declared data class. A field left out stays as it is and null clears it.
    They belong to the agent, not to a version: no draft is saved, what is live does not change, and each field that
    changed is one entry in the audit log.

    Needs agents.edit in the agent's team. 422 `not_in_team` when the owner or sponsor is not an active member of that
    team, 422 `class_below_tools` when the class is lower than the highest its tools declare (`details.minimum`), and
    503 `dependency_unavailable` when the team's people or the tools' classes cannot be read; nothing is saved in any
    of them."""
    row = await changeable(rt, me, agent_id, "edit")
    changes = await checked_changes(rt, me, row, body)
    await registry(rt).set_governance(agent_id, changes, by=me.email)
    return ok(await _view(rt, me, agent_id))


async def checked_tools(rt: Runtime, tool_ids: list[str], granted: list[str]) -> list[str]:
    """The grants to save: a newly added id the directory does not offer is refused; one already granted that is no
    longer offered (stale) is dropped, so a stale grant never blocks saving the rest. One that only loads knowledge
    stays."""
    known = {t["id"] for t in await known_tools(rt)}
    # A plugin turned on moments ago is not in the list kept for 30 s: ask tools-service once more before refusing.
    if any(t not in known and t not in granted and not t.startswith(("workflow:", "agent:")) for t in tool_ids):
        known = {t["id"] for t in await known_tools(rt, fresh=True)}
    known |= set(await held_loading(rt, [t for t in tool_ids if t in granted], known))
    # A workflow or agent grant already held is kept while its target is paused or unpublished (it is simply not
    # offered until it is live again); a new one must be a published workflow or agent the directory offers now.
    offered = [t for t in tool_ids if t in known or (t.startswith(("workflow:", "agent:")) and t in granted)]
    unknown = [t for t in tool_ids if t not in offered and t not in granted]
    for t in unknown:
        if t.startswith("workflow:") and (why := await refusal(rt, t.removeprefix("workflow:"))) is not None:
            raise ValidationFailed(f"{why.message} An agent cannot be granted it.", code=why.code)
        if t.startswith("agent:"):
            aid = t.removeprefix("agent:")
            try:
                row = await registry(rt).row(aid)
            except NotFound as exc:
                raise ValidationFailed(f"Unknown tools: {t}.", code="unknown_tool") from exc
            if row.published_version is None:
                raise ValidationFailed(
                    f"Agent {aid} is not published, so it cannot be granted.",
                    code="not_published",
                )
            offered.append(t)
    leftover = [t for t in unknown if t not in offered]
    if leftover:
        raise ValidationFailed(f"Unknown tools: {', '.join(leftover)}.", code="unknown_tool")
    return offered


async def check_knowledge(rt: Runtime, wanted: list[str], held: list[str]) -> None:
    """Each knowledge value a save adds is a knowledge base id kb-service knows (422 naming the rest): the runtime
    reads these as ids, so a name saved here would leave the agent citing nothing. Values the version already holds
    are kept even when their base is gone, so an agent stays saveable and the page shows them to remove.
    While kb-service cannot answer, a save that adds knowledge is refused (503) rather than accepted unchecked."""
    added = [k for k in wanted if k not in held]
    if not added:
        return
    known = {k.id for k in await rt.kbs().bases()}
    unknown = [k for k in added if k not in known]
    if unknown:
        raise Unprocessable(
            f"{', '.join(unknown)} {'is not a knowledge base' if len(unknown) == 1 else 'are not knowledge bases'}; "
            "pick knowledge bases from the list.",
            code="unknown_knowledge_base",
            details={"knowledgeBases": unknown},
        )


async def agent_users(rt: Runtime, agent_id: str) -> list[dict[str, str]]:
    """The team's workflows that run the agent, each `{kind, id, name}` once: those `used_in_all` names (its own
    one-step workflow aside, which goes with it), and every v2 workflow whose newest version, draft or live, has an
    agent step on it, since a draft names an agent before either is published."""
    out: list[dict[str, str]] = []

    def add(workflow_id: str, name: str) -> None:
        if all(u["id"] != workflow_id for u in out):
            out.append({"kind": "workflow", "id": workflow_id, "name": name})

    for use in (await used_in_all(rt)).get(agent_id, []):
        if not use.get("own"):
            add(str(use["workflowId"]), str(use["workflowName"]))
    for d in await team_workflows(rt):
        if d.get("archived_at"):
            continue
        for node in cast(list[Json], dict(d.get("definition") or {}).get("nodes") or []):
            if (
                node.get("type") == "ops.ai.agent"
                and dict(cast(Json, node.get("parameters") or {})).get("agent") == agent_id
            ):
                add(str(d["workflow_id"]), str(d["name"]))
    return out


async def agent_embeds(rt: Runtime, agent_id: str) -> list[dict[str, str]]:
    """The chat embeds that answer from the agent, each `{kind: "embed", id, name}`. A paused embed counts, since it
    can be resumed; a retired one answers no page again, so it does not."""
    rows = await WidgetDeployments(rt.db).for_team(None)
    return [
        {"kind": "embed", "id": str(r["id"]), "name": str(r["name"])}
        for r in rows
        if r["agent_id"] == agent_id and not r.get("retired_at")
    ]


def _in_use_message(workflows: list[dict[str, str]], embeds: list[dict[str, str]]) -> str:
    parts: list[str] = []
    if workflows:
        names = ", ".join(u["name"] for u in workflows)
        parts.append(
            f"{names} {'runs' if len(workflows) == 1 else 'run'} this agent. Change or remove "
            f"{'it' if len(workflows) == 1 else 'them'} first."
        )
    if embeds:
        names = ", ".join(u["name"] for u in embeds)
        one = len(embeds) == 1
        parts.append(
            f"The chat {'embed' if one else 'embeds'} {names} {'answers' if one else 'answer'} from this agent. "
            f"Retire {'it' if one else 'them'} on Channels first."
        )
    return " ".join(parts)


@router.delete("/{agent_id}", name="delete", tags=["agents"], status_code=204, response_model=None)
async def delete_agent(rt: Rt, me: Cl, _: Tx, agent_id: str) -> Response:
    """Deletes the agent. 409 `in_use` while a workflow of the team runs it or an unretired chat embed answers from
    it, naming each in `details.usedBy` (kind `workflow` or `embed`), so the person changes, removes or retires those
    first."""
    row = await changeable(rt, me, agent_id, "delete")
    workflows, embeds = await agent_users(rt, agent_id), await agent_embeds(rt, agent_id)
    if workflows or embeds:
        raise Conflict(_in_use_message(workflows, embeds), code="in_use", details={"usedBy": [*workflows, *embeds]})
    await registry(rt).hold(agent_id)
    await registry(rt).withdraw_for_delete("agent", agent_id, team=row.team_id, name=row.slug, by=me.actor)
    await registry(rt).delete(agent_id)
    await TemplateCopies(rt.db).removed_record("agent", agent_id)
    # Out of the catalogue once both writes stand, so a failed delete leaves the agent serving as before.
    take_down(rt, agent_id)
    return Response(status_code=204)


@router.get("/{agent_id}/versions", response_model=Envelope[list[AgentVersion]])
async def list_versions(rt: Rt, _: Reader, __: Tx, agent_id: str) -> JSONResponse:
    reg = registry(rt)
    row = await reg.row(agent_id)
    requests = await reg.requests("agent", agent_id)
    pending = next((r for r in requests if r.status == "pending"), None)
    versions = await reg.versions(agent_id)
    rejected = rejected_versions(requests, versions)
    asked = {int(r.version) for r in requests}
    out: list[Json] = []
    for v in versions:
        n = int(v.version)
        # History is what was published or put to a reviewer, plus the one draft; saves the per-save model
        # left behind are not listed.
        if not (v.published_at or n == row.version or n in asked):
            continue
        out.append(
            {
                "version": n,
                "note": v.note,
                "changes": v.changes,
                "current": n == row.published_version,
                "state": version_state(row, n, pending, rejected),
                "savedAt": v.saved_at,
                "savedBy": v.saved_by,
                **({"publishedAt": v.published_at, "publishedBy": v.published_by} if v.published_at else {}),
                # A version waiting in Reviews names its open request, so the page can offer Withdraw.
                **(
                    {"reviewId": review}
                    if (review := pending.id if pending and int(pending.version) == n else v.review_id)
                    else {}
                ),
            }
        )
    return ok(out)


def _meta(thread: StoredThread) -> Json:
    return thread.meta_object()


@router.get("/{agent_id}/runs", response_model=Envelope[list[AgentRun]])
async def recent_runs(
    rt: Rt, me: Reader, _: Tx, agent_id: str, limit: Annotated[int, Query(ge=1, le=50)] = 10
) -> JSONResponse:
    """The agent's newest threads in the selected team: chats with it and runs of its own `agent:<id>` graph. The
    `title` is empty for a chat the caller may not open."""
    await registry(rt).row(agent_id)
    assert rt.graph_store is not None
    own = await rt.graph_store.thread_rows(f"agent:{agent_id}")
    chats = [t for t in await rt.graph_store.thread_rows("agent_wrapper") if _meta(t).get("agentId") == agent_id]
    rows = sorted([*own, *chats], key=lambda t: t.created_at, reverse=True)[:limit]
    return ok(
        [
            {
                "threadId": t.id,
                "kind": "chat" if t.graph == "agent_wrapper" else "graph",
                "title": str(_meta(t).get("title") or "") if may_read_thread(t.model_dump(), me) else "",
                "status": t.status,
                **({"version": t.version} if t.version is not None else {}),
                "startedAt": t.created_at,
                "updatedAt": t.updated_at,
            }
            for t in rows
        ]
    )


@router.delete("/{agent_id}/draft", name="discard_draft", tags=["agents"], response_model=Envelope[Agent])
async def discard_draft(rt: Rt, me: Me, agent_id: str) -> JSONResponse:
    """Drops the draft and returns the agent as its live version. 409 `never_published` when no version is live (the
    draft is the only copy), `no_draft` when there is nothing newer than the live version, and `review_open` while
    a publish request for the draft is pending."""
    await changeable(rt, me, agent_id, "discard the draft of")
    await registry(rt).discard_draft(agent_id, by=me.email)
    return ok(await _view(rt, me, agent_id))


@router.post("/{agent_id}/versions/{version}/restore", response_model=Envelope[Agent])
async def restore_version(rt: Rt, me: Me, agent_id: str, version: int) -> JSONResponse:
    """Copies a version into a new draft; nothing publishes."""
    reg = registry(rt)
    await changeable(rt, me, agent_id, "restore a version of")
    old = await reg.version(agent_id, version)
    await reg.save(agent_id, dict(old.spec), by=me.email, note=f"Restored from v{version}")
    return ok(await _view(rt, me, agent_id))


async def _publish_decision(
    rt: Runtime,
    agent_id: str,
    row: AgentRow,
    version: int,
    document: Json | Literal["read"] | None = "read",
) -> Decision:
    """What the team's publish policy says about publishing `version`; the preview and the publish both ask here, so
    the dialog never promises what the publish does not do."""
    reg = registry(rt)
    spec = (await reg.version(agent_id, version)).spec
    live = await reg.version(agent_id, int(row.published_version)) if row.published_version else None
    return await decide(
        rt, area="agents", team_id=row.team_id, old=live.spec if live else None, new=spec, document=document
    )


@router.get("/{agent_id}/publish-preview", response_model=Envelope[PublishDecisionFields])
async def publish_preview(rt: Rt, me: Me, agent_id: str, version: Annotated[int, Query()]) -> JSONResponse:
    """Whether publishing the newest draft would wait for review, and why; nothing is opened or changed. It waits
    (`policy_unread`) while the team's review, eval or owner rule cannot be read, as the request then does."""
    # The team's publish policy is read from platform-service first, with nothing open.
    document = await team_document(rt)
    async with isolation.request_transaction():
        row = await changeable(rt, me, agent_id, "publish")
        require_newest_draft(row, version)
        decision = await _publish_decision(rt, agent_id, row, version, document)
    # An eval or owner rule nobody could read holds the request (request_publish); the dialog says so first. Asked
    # with the transaction closed: both rules are read from platform-service and add no statement here.
    return ok(_held(decision, await _rules_unread(rt, row)).record())


# The problems that hold a publish request for a reviewer instead of refusing it: a rule that could not be read.
HELD: Final = frozenset({eval_gate.SETTING_UNREAD, *owner_gate.UNREAD_KINDS})


def _held(decision: Decision, unread: bool) -> Decision:
    """`decision`, waiting for a reviewer whatever the policy when a rule could not be read (`policy_unread`)."""
    return replace(decision, review_required=True, reason="policy_unread") if unread else decision


async def _rules_asked(rt: Runtime, row: AgentRow) -> tuple[bool | None, list[Json]]:
    """The team's eval rule and owner rule as platform-service answers them: whether evals are required (None when it
    cannot be read) and the owner problems (`owner_gate`). Neither touches the database, so a route asks with no
    connection held."""
    return await eval_gate.evals_required(rt, row.team_id), await owner_gate.problems(rt, row)


async def _rules_unread(rt: Runtime, row: AgentRow) -> bool:
    """Whether the team's eval rule or owner rule cannot be read now. The eval cases and runs, which the preview does
    not show, are left to the check and the publish."""
    evals, owner = await _rules_asked(rt, row)
    return evals is None or any(p["kind"] in owner_gate.UNREAD_KINDS for p in owner)


async def _publish_problems(
    rt: Runtime, row: AgentRow, version: int, spec: Json, asked: tuple[bool | None, list[Json]] | None = None
) -> list[Json]:
    """What stops a version's publish: what its brief names and the agent lacks, what in the skills it pins must not
    run as stored, its evals (`eval_gate`) and its owner (`owner_gate`). The check and the publish both read this
    list. `asked` is the two rules when the caller asked them itself (`_rules_asked`)."""
    brief = cast(list[Json], agent_brief.publish_problems(spec))
    pins = cast(list[Json], await skill_pin_problems(rt, spec))
    # The spec file's rules, read again now: a helper, skill or tool the draft named at its save may have gone since.
    from .agent_spec import spec_problems  # noqa: PLC0415 - agent_spec imports this module's changeable

    broken: list[Json] = [
        {"kind": "spec_invalid", "message": f"{p.message} ({p.path or '/'}, {p.code})"}
        for p in await spec_problems(rt, row, spec)
    ]
    evals, owner = asked if asked is not None else await _rules_asked(rt, row)
    return [*brief, *pins, *broken, *(await eval_gate.gate_with(rt, row, version, evals))[0], *owner]


@router.get("/{agent_id}/prompt", name="prompt", tags=["agents"], response_model=Envelope[AgentPrompt])
async def agent_prompt(
    rt: Rt, _: Reader, __: Tx, agent_id: str, version: Annotated[int | None, Query()] = None
) -> JSONResponse:
    """The prompt a version gives the model (the newest when none is named), with each mention as the name the model
    knows it under and the never rules last. Nothing is changed."""
    reg = registry(rt)
    n = version if version is not None else (await reg.row(agent_id)).version
    return ok({"version": n, "text": agent_brief.prompt_view((await reg.version(agent_id, n)).spec)})


@router.get("/{agent_id}/publish-check", response_model=Envelope[AgentPublishCheck])
async def publish_check(rt: Rt, me: Me, agent_id: str, version: Annotated[int, Query()]) -> JSONResponse:
    """What stops the newest draft from being published, each with the field it is in (`position`): a reference the
    brief names that the agent does not hold, or no owner while the team requires one. Nothing is
    opened or changed; the publish refuses the same list (422 `cannot_publish`). A rule that could not be read
    (`eval_setting_unread`, `owner_setting_unread`, `owner_unread`) is a warning: `canRequest` stays true and the
    request waits for a reviewer. 422 `not_newest_draft` for any other version."""
    async with isolation.request_transaction():
        row = await changeable(rt, me, agent_id, "publish")
        require_newest_draft(row, version)
    # The team's rules are asked of platform-service between the two reads, with no connection held.
    asked = await _rules_asked(rt, row)
    async with isolation.request_transaction():
        spec = (await registry(rt).version(agent_id, version)).spec
        problems = await _publish_problems(rt, row, version, spec, asked)
    # An unread rule (HELD) is listed but does not stop the request: it holds it for a reviewer (request_publish).
    blockers = [blocker_of(cast(Problem, p)) for p in problems]
    for b in blockers:
        if b["code"] in HELD:
            b["level"] = "warning"
    return ok({"canRequest": all(p["kind"] in HELD for p in problems), "problems": problems, "blockers": blockers})


@router.post("/{agent_id}/publish-requests", response_model=Envelope[PublishReview], status_code=201)
async def request_publish(rt: Rt, me: Me, agent_id: str, body: PublishRequestInput) -> JSONResponse:
    """Opens an `agent_publish` review for the newest draft, or publishes it at once when the team's publish policy
    needs no review (`publish_preview` says which beforehand): its definition goes live and its graph compiles. It
    waits for a reviewer whatever the policy while the team's eval or owner rule cannot be read (`policy_unread`)."""
    reg = registry(rt)
    row = await changeable(rt, me, agent_id, "publish")
    require_newest_draft(row, body.version)
    v = await reg.version(agent_id, body.version)
    spec = v.spec
    problems = await _publish_problems(rt, row, body.version, spec)
    # An unread rule holds the request for a reviewer, as an unread publishReview does; the approval reads the rule
    # again and refuses while it is still unread (publish_reviews.decide), so nothing publishes unchecked.
    unread = any(p["kind"] in HELD for p in problems)
    problems = [p for p in problems if p["kind"] not in HELD]
    if problems:
        raise Unprocessable(
            "This version cannot be published yet: " + " ".join(str(p["message"]) for p in problems),
            code="cannot_publish",
            details={"problems": cast(JsonList, problems)},
        )
    for alias in limits_of(spec).allowed_models:
        await require_known_alias(rt, alias)
    assert rt.model_aliases is not None
    await check_temperature_range(rt.model_aliases, spec, rt.settings.model_alias, at_publish=True)
    named = cast(dict[str, str], spec.get("accounts") or {})
    await require_team_accounts(rt, str(row.team_id or ""), [("The agent", a, n) for a, n in named.items()])
    decision = _held(await _publish_decision(rt, agent_id, row, body.version), unread)
    approved = not decision.review_required
    published = row.published_version
    live = (await reg.version(agent_id, published)).spec if published is not None else None
    review_body = {
        **agent_review_body(agent_id, spec, row, v, live=live, note=body.note, by=me.email),
        **decision.record(),
        **await publish_reviews.follows(rt, "agent", agent_id, body.follows),
    }
    async with publish_and_serve(rt, agent_id, spec, v) if approved else reg.held(agent_id, v):
        # Asking for the newest draft replaces a request still waiting on an older version (a seed change, a
        # colleague's), so the version that goes live is the one holding the newest grants.
        req = await reg.open_request(
            "agent",
            agent_id,
            body.version,
            note=body.note,
            by=me.actor,
            body=review_body,
            approved=approved,
            replaces_older=True,
        )
        if approved:
            await reg.publish(agent_id, body.version, by=req.decided_by, review_id=req.id)
    return ok(
        review_view(req, name=narrow.required(spec, "name", str), slug=row.slug, sla_hours=await sla_hours(rt)),
        status=201,
    )


@router.post("/{agent_id}/paused", response_model=Envelope[Agent])
async def set_paused(rt: Rt, me: Me, agent_id: str, body: PausedInput) -> JSONResponse:
    """Pausing stops new chats and new agent-graph threads; resuming serves the published version again. A builder or
    admin of the owning team pauses, as for a workflow (engine_lifecycle)."""
    reg = registry(rt)
    await changeable(rt, me, agent_id, "pause" if body.paused else "resume")
    built: ServedAgent | None = None
    async with reg.held(agent_id) as row:  # a publish beside this waits, and then serves its own version
        published = row.published_version
        if body.paused and published is None:
            raise Conflict("This agent has never been published, so there is nothing to pause.", code="not_published")
        if not body.paused and published is not None:
            # Built before the resume is saved, so an agent that cannot be built stays paused.
            built = build_agent(rt, agent_id, published, await published_settings(rt, agent_id, published))
        await reg.set_paused(agent_id, body.paused)
    if body.paused:
        take_down(rt, agent_id)
    elif built is not None:
        serve(rt, built)
    return ok(await _view(rt, me, agent_id))


@router.post("/{agent_id}/test", name="test", tags=["agents"], response_model=Envelope[AgentTestTurn])
async def test_agent(rt: Rt, me: Me, agent_id: str, body: TestInput) -> JSONResponse:
    """One kernel turn on the newest version, draft or not, with no thread kept: the single-turn harness API scripts
    and use cases drive. A write tool stops at its gate, so the reply says where production would pause instead of
    acting. The console tests on a real thread instead (POST /chat/threads with test: true); this
    route goes once the use cases that call it move there."""
    row = await changeable(rt, me, agent_id, "test")
    with asked_by(person_email(me)):
        return ok(await one_test_turn(rt, agent_id, body.message, row=row))


@router.post("/{agent_id}/eval-runs", response_model=Envelope[EvalRunRecord | AgentEvalRun])
async def create_eval_run(
    rt: Rt, me: Me, agent_id: str, body: Annotated[EvalRunInput, Body(default_factory=EvalRunInput)]
) -> JSONResponse:
    """Scores cases on the newest version through the same one-turn test path. With no cases in the body it runs the
    agent's saved cases, also on the live version when that is another one, and keeps the run (`EvalRunRecord`), so
    repeating it makes a second run. With cases in the body it scores them and keeps nothing (`AgentEvalRun`). Empty
    cases and an unknown check type are 422."""
    if body.trigger not in (None, TRIGGER_MANUAL, TRIGGER_CLI):
        raise Unprocessable(f"{body.trigger!r} is not a run trigger: use manual or cli.", code="bad_trigger")
    row = await registry(rt).row(agent_id)
    can(caller_of(me), "evals", "run", team=row.team_id, what=f"agent {row.slug}")
    if body.cases is None:
        return ok(await run_saved(rt, me, row, trigger=body.trigger or TRIGGER_MANUAL))
    cases = parse_cases([item.model_dump(by_alias=True) for item in body.cases])
    turn = version_turn(rt, row, int(row.version))
    with asked_by(person_email(me)):
        return ok(await run_eval(agent_id, cases, turn, judge=judge_for(rt), prices=prices_of(rt)))


@router.post(
    "/{agent_id}/jobs",
    status_code=201,
    response_model=Envelope[JobArmed],
    response_model_exclude_none=True,
    responses={200: {"model": Envelope[JobArmed], "description": "A run already holds this key"}},
)
async def create_job(rt: Rt, me: Me, agent_id: str, body: JobInput) -> JSONResponse:
    """Arm one due tick on the existing timer clock. A repeated key is one run. Where the database keeps no timers
    (SQL Server), a later `dueAt` is refused and a job for now still runs."""
    await changeable(rt, me, agent_id, "run")
    await refuse_new_turns(rt, agent_id)
    delay = 0.0
    if body.due_at:
        from datetime import UTC, datetime  # noqa: PLC0415

        try:
            due = datetime.fromisoformat(body.due_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationFailed(f"{body.due_at!r} is not a date.", code="not_a_date") from exc
        if due.tzinfo is None:
            due = due.replace(tzinfo=UTC)
        delay = (due - datetime.now(UTC)).total_seconds()
    if delay > 0 and not store_of(rt).enabled:
        # Before the thread opens, which would hold the key.
        raise Unprocessable("This installation can't start an agent at a later time yet.", code="no_timers")
    store = graph_store(rt)
    thread_id = new_id("gth")
    row, created = await store.open_thread(
        thread_id,
        f"agent:{agent_id}",
        {
            "ownerEmail": me.email,
            "startedBy": me.email,
            "schedule": {"agentId": agent_id, "message": body.message, "key": body.key},
        },
        me.team_id,
        now_iso(),
        external_key=f"job:{agent_id}:{body.key}",
    )
    if not created:
        return ok({"threadId": row.id, "duplicate": True, "key": body.key})
    armed = await arm_job(rt, row.id, delay=delay, key=body.key)
    return ok({"threadId": row.id, "key": body.key, **armed}, status=201)
