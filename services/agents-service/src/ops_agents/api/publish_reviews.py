"""Agent, guardrail, skill and workflow publish requests as reviews: the view, the decide rules and the publish an
approval runs. The publish-request routes and the Reviews facade both call these, so a request decided from either
place is held to the same rules: the requester cannot decide, nor can whoever saved the version, and rejecting or
returning needs a reason."""

from __future__ import annotations

from typing import cast

from ops_agents.graphs.definition import WorkflowDefinition
from ops_agents.store.agent_registry import PublishRequestRow
from ops_agents.store.guardrails import registry_guardrails
from ops_agents.store.publish_log import Step
from ops_agents.store.review_sources import ReviewSources
from ops_agents.store.skills import registry_skills
from ops_agents.store.widgets import registry_widgets
from ops_agents.store.workflow_registry import registry_workflows
from ops_engine.store import DefinitionRow
from ops_service_kit import narrow
from ops_service_kit.errors import Conflict, NotFound, Unprocessable, ValidationFailed
from ops_service_kit.http import JsonList
from ops_store import isolation

from . import (
    deployment_reviews,
    egress_host_reviews,
    engine_lifecycle,
    eval_gate,
    owner_gate,
    service_events,
    tool_access_reviews,
    tool_module_reviews,
)
from .agent_registry import (
    PLATFORM_CHANGE,
    ReviewView,
    deleted_record,
    publish_and_serve,
    registry,
    review_view,
)
from .auth import Principal, require_asker, require_not_own, require_reviews_decide, review_teams
from .deps import Runtime
from .guardrails import guardrails
from .guardrails import publish as publish_guardrail
from .review_sla import sla_hours
from .skills import publish as publish_skill
from .skills import review_body as skill_review_body
from .skills import skills
from .widgets import publish as publish_widget
from .widgets import widgets
from .workflow_registry import publish as publish_workflow
from .workflow_registry import registry as workflow_registry

ID_PREFIXES = ("AGP-", "WFP-", "GRP-", "SKP-", "WDP-", "DPR-", "TMP-", "TAR-", "EGH-")
# Kinds whose request names who saved the change; that person never decides it.
SAVED_KINDS = ("agent", "guardrail", "skill", "widget", deployment_reviews.KIND, tool_module_reviews.KIND)
# Kinds whose requester may take a waiting request back. A tool module or new host is applied by tools-service on every
# decision, so a withdraw here would leave tools-service holding a review nobody can decide.
WITHDRAWABLE = ("agent", "guardrail", "skill", "widget", engine_lifecycle.KIND, "workflow")
WITHDRAWN_EVENT = "publish_request.withdrawn"
# Kinds that publish a record of a registry table, by the table that names its owning team.
RECORDS = {
    "guardrail": registry_guardrails,
    "skill": registry_skills,
    "widget": registry_widgets,
    "workflow": registry_workflows,
}
# Kinds besides agents whose record is versioned, by the registry that holds it.
REGISTRIES = {"guardrail": guardrails, "skill": skills, "widget": widgets}
# The owner of a request whose record is gone: no team's, unlike None, a record every team sees. No team id is
# empty, so it matches none.
GONE = ""


def is_request_id(review_id: str) -> bool:
    return review_id.startswith(ID_PREFIXES)


async def view(
    rt: Runtime,
    req: PublishRequestRow,
    *,
    names: dict[tuple[str, int], str] | None = None,
    agents: dict[tuple[str, int], tuple[str, str]] | None = None,
) -> ReviewView:
    """`names`: the workflow versions' names, and `agents` each agent version's name and slug (named_versions), read
    together by a list so a request reads none of its own."""
    if req.kind == deployment_reviews.KIND:
        return await deployment_reviews.view(rt, req)
    if req.kind == tool_module_reviews.KIND:
        return await tool_module_reviews.view(rt, req)
    if req.kind == tool_access_reviews.KIND:
        return await tool_access_reviews.view(rt, req)
    if req.kind == egress_host_reviews.KIND:
        return await egress_host_reviews.view(rt, req)
    if req.kind == "widget":
        v = review_view(
            req, name=narrow.required(req.body, "widgetName", str), slug=req.subject_id, sla_hours=await sla_hours(rt)
        )
        v.pop("publish", None)
        policy = {**v["policy"], "id": "gp_widget_publish", "name": "Widget publish"}
        return cast(
            ReviewView,
            {
                **v,
                "workflowId": "",
                "actionTool": "publish_widget",
                "policy": policy,
                "reasoning": req.body["changes"],
            },
        )
    if req.kind == "skill":
        kept = deleted_record(req)
        slug = narrow.required(kept, "slug", str) if kept else (await skills(rt).row(req.subject_id)).slug
        v = review_view(req, name=narrow.required(req.body, "skillName", str), slug=slug, sla_hours=await sla_hours(rt))
        v.pop("publish", None)
        policy = {**v["policy"], "id": "gp_skill_publish", "name": "Skill publish"}
        return cast(
            ReviewView,
            {
                **v,
                "workflowId": "",
                "kind": "skill_publish",
                "actionTool": "publish_skill",
                "policy": policy,
                "reasoning": req.body["changes"],
                "skillPublish": await skill_review_body(rt, req),
            },
        )
    if req.kind == "guardrail":
        if (kept := deleted_record(req)) is not None:
            name, slug = narrow.required(kept, "name", str), narrow.required(kept, "slug", str)
        else:
            row = await guardrails(rt).row(req.subject_id)
            name, slug = row.name, row.slug
        # A guardrail publish shows as a publish request; the topics it would block are its reasoning.
        v = review_view(req, name=name, slug=slug, sla_hours=await sla_hours(rt))
        v.pop("publish", None)
        topics = narrow.an_object(req.body["config"], "the guardrail's config")["topics"]
        policy = {**v["policy"], "id": "gp_guardrail_publish", "name": "Guardrail publish"}
        return cast(
            ReviewView,
            {**v, "workflowId": "", "actionTool": "publish_guardrail", "policy": policy, "reasoning": topics},
        )
    if req.kind == "agent":
        key = (str(req.subject_id), int(req.version))
        found = agents if agents is not None else await registry(rt).named_versions({key})
        if key not in found:
            raise NotFound(f"Agent {key[0]} version {key[1]}")
        name, slug = found[key]
        return review_view(req, name=name, slug=slug, sla_hours=await sla_hours(rt))
    if req.kind == engine_lifecycle.KIND:
        subject = str(req.subject_id)
        named = None if names is None else names.get((subject, int(req.version)), subject)
        return await engine_lifecycle.view(rt, req, name=named)
    row = await workflow_registry(rt).find(req.subject_id)
    return review_view(req, name=row.name if row else req.subject_id, slug="", sla_hours=await sla_hours(rt))


async def get(rt: Runtime, request_id: str) -> ReviewView:
    """The request and the check that the acting team may open it come first, so a request of another team is not found
    before any other service is asked; the deadline policy is then read with nothing open and the view built."""
    async with isolation.request_transaction():
        req = await registry(rt).request(request_id)
        if not await in_acting_team(rt, req, asked_from=True):
            raise NotFound(f"Publish request {request_id}")
    await sla_hours(rt)
    async with isolation.request_transaction():
        # A copy, as the Reviews facade answers every kind of review (hitl_facade).
        return (await view(rt, req)).copy()


async def in_acting_team(rt: Runtime, req: PublishRequestRow, *, asked_from: bool = False) -> bool:
    """A publish request is a task of the team that owns what it ships (`_owners`), as a run's review is its team's: it
    is listed and counted there, and in every team when no team owns it. A security change to a tool module is the
    Security team's. `asked_from` also lets the team that asked open it by id (a module's page shows its pending
    review). Requests are stored per tenant, so this is the team rule for them; with no acting team (a service acting
    for the tenant) every request is read."""
    acting = isolation.team()
    if acting is None:
        return True
    owner = await _owner(rt, req)
    asked = req.body.get("teamId") if asked_from else None
    return owner is None or (owner != GONE and acting in (owner, asked))


async def _owners(
    rt: Runtime, requests: list[PublishRequestRow], versions: dict[tuple[str, int], DefinitionRow]
) -> list[str | None]:
    """The team that owns what each request would ship: the team kept with a request whose record was deleted, else
    the record's own, None when no team owns it, or owned it when it was deleted, and GONE when the record is no
    longer there and its request kept nothing of it. Agents are read in one
    query and workflows from the versions already read (`versions`, the requested versions), so a list's reads do not
    grow with its agents and workflows. Read whoever is acting: the owning team decides who may review."""
    agents = await registry(rt).tenant_owners({str(r.subject_id) for r in requests if r.kind == "agent"})
    out: list[str | None] = []
    for r in requests:
        subject = str(r.subject_id)
        if r.team_id or deleted_record(r):
            out.append(r.team_id or None)
        elif r.kind == "agent":
            out.append(agents[subject] or None if subject in agents else GONE)
        elif r.kind == engine_lifecycle.KIND:
            row = versions.get((subject, int(r.version)))
            out.append(row.team_id or None if row and engine_lifecycle.is_asked(r, row) else GONE)
        elif (table := RECORDS.get(r.kind)) is not None:
            held = await registry(rt).tenant_owners({subject}, table)
            out.append(held[subject] or None if subject in held else GONE)
        else:
            out.append(await _named_team(rt, r))
    return out


async def _owner(rt: Runtime, req: PublishRequestRow) -> str | None:
    key = (str(req.subject_id), int(req.version))
    versions = await engine_lifecycle.definitions(rt).pinned({key}) if req.kind == engine_lifecycle.KIND else {}
    return (await _owners(rt, [req], versions))[0]


async def _named_team(rt: Runtime, req: PublishRequestRow) -> str | None:
    """The team of a request that publishes no registry record: the one it names, or the Security team. GONE for a
    kind this service does not know, so one such row is hidden and the Reviews list still opens."""
    if req.kind == deployment_reviews.KIND:
        return deployment_reviews.team(req)
    if req.kind == tool_module_reviews.KIND:
        return await tool_module_reviews.team(rt, req)
    if req.kind == tool_access_reviews.KIND:
        return tool_access_reviews.team(req)
    if req.kind == egress_host_reviews.KIND:
        return await egress_host_reviews.team(rt)
    return GONE


async def all_views(rt: Runtime) -> list[ReviewView]:
    """The acting team's publish requests (`in_acting_team`), pending and decided, for the Reviews list. A tool
    access request still pending is not one: it runs as its system workflow now, and listing both would show it
    twice."""
    out: list[ReviewView] = []
    capped = await ReviewSources(rt.db).publish_requests(rt.settings.review_list_rows_per_source)
    requests = capped
    pinned = {(str(r.subject_id), int(r.version)) for r in requests if r.kind == engine_lifecycle.KIND}
    versions = await engine_lifecycle.definitions(rt).pinned(pinned)
    acting = isolation.team()
    if acting is not None:
        owners = await _owners(rt, requests, versions)
        requests = [r for r, owner in zip(requests, owners, strict=True) if owner is None or owner == acting]
    names = {k: row.name for k, row in versions.items()}
    asked = {(str(r.subject_id), int(r.version)) for r in requests if r.kind == "agent"}
    agents = await registry(rt).named_versions(asked)
    for req in requests:
        if req.kind == tool_access_reviews.KIND and req.status == "pending":
            continue
        try:
            out.append(await view(rt, req, names=names, agents=agents))
        except Exception:
            continue
    return out


async def subject_team(rt: Runtime, req: PublishRequestRow) -> str | None:
    """The team that owns what a publish request would ship, which is the team that reviews it; None when no team owns
    it (a seeded record every team sees). Not found when the record is gone: nobody opens or decides its request."""
    team = await _owner(rt, req)
    if team == GONE:
        raise NotFound(f"Publish request {req.id}")
    return team


async def require_may_open(rt: Runtime, req: PublishRequestRow, approver_teams: list[str]) -> str | None:
    """The owning team (`subject_team`), for a caller who opens the request in the team they act in or reviews for the
    owning team from another one. Not found for anyone else, in the words an unknown id gets."""
    team = await subject_team(rt, req)
    if team is not None and team not in approver_teams and not await in_acting_team(rt, req, asked_from=True):
        raise NotFound(f"Publish request {req.id}")
    return team


async def require_publish_reviewer(rt: Runtime, req: PublishRequestRow, approver_teams: list[str]) -> None:
    """A reviewer or admin of the owning team decides a publish; one no team owns, a reviewer or admin of
    any team. Not found for a caller who may not open it."""
    team = await require_may_open(rt, req, approver_teams)
    if team is not None:
        require_reviews_decide(approver_teams, team, f"the publish of {req.subject_id}")
    elif not approver_teams:
        require_reviews_decide(approver_teams, "any team", f"the publish of {req.subject_id}")


async def require_publish_decider(rt: Runtime, req: PublishRequestRow, approver: Principal) -> None:
    """Who decides a publish: a reviewer or admin of the owning team, and not who asked for it or saved the version
    unless they hold Approvals decide in the owning team."""
    await require_publish_reviewer(rt, req, review_teams(approver))
    await require_not_asker(rt, req, approver)


async def require_not_asker(rt: Runtime, req: PublishRequestRow, approver: Principal) -> None:
    """Who asked for the publish or saved the version does not decide it unless they hold Approvals decide."""
    # A saver named as anything but a string is refused rather than read as nobody.
    named = req.body.get("savedBy") if req.kind in SAVED_KINDS else None
    saved = None if named is None else narrow.required(req.body, "savedBy", str)
    require_not_own(
        approver,
        [req.requested_by, saved],
        team=await subject_team(rt, req),
        what=f"the publish of {req.subject_id}",
    )


async def decide(
    rt: Runtime,
    approver: Principal,
    request_id: str,
    *,
    decision: str,
    reason: str | None,
) -> ReviewView:
    """Decides a publish request as `approver`, from the teams where they hold reviews.decide (any team for dev)."""
    reg = registry(rt)
    req = await reg.request(request_id)
    if req.kind == tool_access_reviews.KIND:
        await require_may_open(rt, req, review_teams(approver))
        raise Conflict(
            "Tool access requests are decided in their workflow run now; open it from the module's Access tab.",
            code="decided_in_workflow",
        )
    await require_publish_reviewer(rt, req, review_teams(approver))
    if decision not in ("approved", "rejected", "returned"):
        raise ValidationFailed(f"Unknown decision {decision}.")
    if req.status != "pending":
        raise Conflict(f"{request_id} was already {req.status}.", code="already_decided")
    await require_not_asker(rt, req, approver)
    reason = (reason or "").strip() or None
    if decision != "approved" and reason is None:
        raise ValidationFailed("A reason is required to reject or return.", code="reason_required")
    # The reviewer holds reviews.decide in the owning team, which need not be the team they act in: the publish reads
    # and writes the record as that team, as the record's own page would.
    with isolation.scope(isolation.tenant(), await subject_team(rt, req) or isolation.team()):
        if req.kind == tool_module_reviews.KIND:
            # tools-service applies every decision, not only an approval: a no withdraws the version or returns it to
            # draft.
            await _record(rt, req, decision, approver, reason)
            await tool_module_reviews.apply(rt, req)
        elif req.kind == egress_host_reviews.KIND:
            await _record(rt, req, decision, approver, reason)
            await egress_host_reviews.apply(rt, req)
        elif decision == "approved":
            await _approve(rt, req, approver, reason)
        else:
            await _record(rt, req, decision, approver, reason)
        return (await view(rt, await reg.request(request_id))).copy()


async def _record(rt: Runtime, req: PublishRequestRow, decision: str, approver: Principal, reason: str | None) -> None:
    if not await registry(rt).decide_request(req.id, cast(Step, decision), approver.actor, reason):
        raise Conflict(f"{req.id} was decided by someone else first.", code="already_decided")


async def _approve(rt: Runtime, req: PublishRequestRow, approver: Principal, reason: str | None) -> None:
    """The approval and the publish it runs, saved together or not at all, so a publish that fails leaves the request
    pending. What asks another service or can fail without the database comes first, with no transaction open; the
    agent is served only once its publish is committed."""
    if req.kind == "agent":
        await _require_publishable(rt, req)
        subject, version = str(req.subject_id), int(req.version)
        asked = await registry(rt).version(subject, version)
        saving = publish_and_serve(rt, subject, asked.spec, asked)
    elif req.kind in REGISTRIES:
        saving = REGISTRIES[req.kind](rt).held(str(req.subject_id))
    else:
        if req.kind == engine_lifecycle.KIND:
            await engine_lifecycle.require_agents_running(rt, req)
        saving = isolation.request_transaction()
    async with saving:
        # A versioned record is held before its request is locked; a workflow's request is locked before the workflow.
        # A delete takes them in the same order (`withdraw_for_delete`).
        await _record(rt, req, "approved", approver, reason)
        await _publish(rt, req, approver.actor)


async def _require_publishable(rt: Runtime, req: PublishRequestRow) -> None:
    """A run that failed after the request opened stops the approval with the refusal the publish request gives:
    422 `cannot_publish`, the same `PublishBlocker` list in `details.problems`, and the request stays pending. Read as
    the agent's team, as the publish itself is. The agent's owner is checked again too, since they may have been
    cleared or left the team; not on the platform's own change (`PLATFORM_CHANGE`), which is held to its evals only."""
    with isolation.scope(isolation.tenant(), await subject_team(rt, req) or isolation.team()):
        row = await registry(rt).row(req.subject_id)
        owner = [] if req.body.get(PLATFORM_CHANGE) is True else await owner_gate.problems(rt, row)
        if found := [*await eval_gate.problems(rt, row, int(req.version)), *owner]:
            raise Unprocessable(
                "This version cannot be approved yet: " + " ".join(str(p["message"]) for p in found),
                code="cannot_publish",
                details={"problems": cast(JsonList, found)},
            )


async def _publish(rt: Runtime, req: PublishRequestRow, by: str) -> None:
    subject, version = req.subject_id, int(req.version)
    if req.kind == deployment_reviews.KIND:
        await deployment_reviews.apply(rt, req, by)
        return
    if req.kind == "guardrail":
        await publish_guardrail(rt, req, by)
        return
    if req.kind == "skill":
        await publish_skill(rt, req, by)
        return
    if req.kind == "widget":
        await publish_widget(rt, req, by)
        return
    if req.kind == engine_lifecycle.KIND:
        await engine_lifecycle.approve(rt, req, by)
        return
    if req.kind == "agent":
        await registry(rt).publish(subject, version, by=by, review_id=req.id)
        return
    d = WorkflowDefinition.model_validate(req.body["definition"])
    await publish_workflow(
        rt,
        subject,
        d,
        narrow.an_object(req.body["graph"], "the workflow graph"),
        note=req.note,
        by=by,
        review_id=req.id,
    )


async def withdraw(rt: Runtime, me: Principal, request_id: str) -> ReviewView:
    """The requester takes back a waiting request: it is marked withdrawn and leaves the reviewer's queue, the version
    it named reads as a draft again (its state is read from the requests), and a `publish_request.withdrawn` event
    records it in the activity log. Only the person who asked may withdraw; 409 once decided, whoever got there
    first."""
    reg = registry(rt)
    async with isolation.request_transaction():
        req = await reg.request(request_id)
        if not await in_acting_team(rt, req, asked_from=True):
            raise NotFound(f"Publish request {request_id}")
    if req.kind not in WITHDRAWABLE:
        raise Conflict(f"A {req.kind} review is decided in Reviews; it cannot be withdrawn.", code="not_withdrawable")
    # The asker rule (E50): taking back one's own request is the requester's act, so no role grants it to another.
    require_asker(me, req.requested_by, what=f"the withdraw of {request_id}")
    if req.status != "pending":
        raise Conflict(f"{request_id} was already {req.status}.", code="already_decided")
    team = await subject_team(rt, req) or isolation.team() or ""
    if not await reg.withdraw_request(request_id, me.email, team=team):
        raise Conflict(f"{request_id} was decided before it could be withdrawn.", code="already_decided")
    await service_events.emit(
        rt,
        name=WITHDRAWN_EVENT,
        key=f"withdraw:{request_id}",
        team_id=team,
        source="agents",
        actor=me.email,
        payload={"reviewId": request_id, "kind": req.kind, "subjectId": req.subject_id, "version": req.version},
    )
    return await get(rt, request_id)


async def follows(rt: Runtime, kind: str, subject_id: str, request_id: str | None) -> dict[str, str]:
    """The `follows` a new request records when it sends again what an earlier, withdrawn request asked: the earlier
    one must be the same subject's and withdrawn, so its comments are the ones the reviewer sees again."""
    if request_id is None:
        return {}
    earlier = await registry(rt).request(request_id)
    if earlier.kind != kind or str(earlier.subject_id) != subject_id or earlier.status != "withdrawn":
        raise ValidationFailed(
            f"{request_id} is not a withdrawn request for this {kind}.", code="follows_not_withdrawn"
        )
    return {"follows": request_id}
