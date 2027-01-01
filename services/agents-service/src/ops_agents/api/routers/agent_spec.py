"""/v1/agents/.../spec: an agent as one document (docs/design/agents-v2/agent-spec-file.md), read, saved, checked and
compared, one route per job. The document is mapped onto the stored agent version (ops_agents.domain.agent_spec), so
the console's editor keeps reading and saving the same version.

Every route that names an agent reads its row first, so another tenant's or a deleted agent answers 404 before the
body is looked at. A save asks tools-service, kb-service and models-service with nothing open, and is refused (503
`dependency_unavailable`) rather than saved unchecked when one cannot answer.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, TypeAlias, cast

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from ops_access import can
from ops_agent_kernel import loop_kinds
from ops_agent_kernel.events import TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.layout import required_tools
from ops_agent_kernel.ports import ToolExecutor, ToolOutcome
from ops_agent_kernel.types import AgentSettings, PromptFragment, TurnResult
from ops_agents.activities.agent_limits import check_limits, limits_of
from ops_agents.activities.knowledge import KnowledgeUnavailable
from ops_agents.activities.tool_directory import ToolsUnavailable
from ops_agents.app import agent_spec as checks
from ops_agents.app import instruction_sections
from ops_agents.app import spec_drafts as drafts
from ops_agents.app.agent_spec import HelperFacts, Versions
from ops_agents.app.instruction_sections import SectionList, headings, menu_labels
from ops_agents.domain import agent_spec as doc
from ops_agents.graphs.metering import step_calls
from ops_agents.graphs.turn_requests import Bases, Differences, TurnIds, turn_request
from ops_contracts.loops import LoopKindOut, Requirement
from ops_identity.fastapi import Tx
from ops_metering import Budget
from ops_service_kit.errors import (
    ApiError,
    Conflict,
    Forbidden,
    ServiceUnavailable,
    TooManyRequests,
    Unprocessable,
    ValidationFailed,
)
from ops_service_kit.http import Envelope, Json, JsonList, JsonValue
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.narrow import json_list
from ops_store import isolation

from ...store.agent_registry import AgentRow, digest_of
from ...store.instruction_sections import InstructionSections
from ...store.versioned import refuse_stale
from ..agent_governance import exported_governance
from ..agent_registry import AgentSpec as StoredSpec
from ..agent_registry import definition_of, registry
from ..agent_spec_schemas import (
    HelperView,
    SpecCheck,
    SpecDiff,
    SpecDiffIn,
    SpecDraft,
    SpecDraftIn,
    SpecIn,
    SpecSave,
    SpecTryIn,
    SpecTryOut,
    SpecView,
)
from ..agent_test import defined_turn
from ..auth import Principal, caller, caller_in, caller_of, person_email, reader_of, require_builder
from ..budgets import spending_from
from ..chat_threads import may_open_helper
from ..child_runs import refusal
from ..deps import Runtime, runtime
from ..envelope import ok
from ..guardrails import guardrails, resolve_pins
from ..model_aliases import ModelsUnavailable, chat_aliases, check_temperature_range, model_setting_problem
from ..rights import rights
from ..run_person import asked_by
from ..skills import check_pins_hold, skills
from ..skills import pin as pin_skill
from ..widgets import published as published_widget
from .agents import changeable
from .tool_catalog import directory_if_read, held_loading, known_tools

router = APIRouter(prefix="/v1/agents", dependencies=[Depends(caller_in("agents"))])
Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Cl: TypeAlias = Annotated[Principal, Depends(caller)]  # noqa: UP040
Reader: TypeAlias = Annotated[Principal, Depends(reader_of("agents"))]  # noqa: UP040


def _unavailable(what: str, exc: Exception) -> ServiceUnavailable:
    del exc
    return ServiceUnavailable(
        f"{what} cannot answer, so the spec cannot be checked; try again shortly.", code="dependency_unavailable"
    )


class RouteRecords:
    """`SpecRecords` from this service's registries and the other services, each asked at most once per check.
    `held` is the agent's newest version: a tool or knowledge base it already holds stays valid after it is gone
    from the offer, so any tab can still save until the builder removes it."""

    def __init__(self, rt: Runtime, held: Json | None = None) -> None:
        self.rt = rt
        self._tools: set[str] | None = None
        self._held_tools = {str(t) for t in cast(list[object], (held or {}).get("toolIds") or [])}
        self._held_bases = {str(k) for k in cast(list[object], (held or {}).get("collections") or [])}

    async def tools(self) -> set[str]:
        if self._tools is None:
            try:
                self._tools = {str(t["id"]) for t in await known_tools(self.rt, fresh=True)} | self._held_tools
            except ToolsUnavailable as exc:
                raise _unavailable("The tools service", exc) from exc
        return self._tools

    async def keep_loading(self, names: list[str]) -> None:
        """Lets the tools of `names` that only load knowledge stand, for a document that holds
        them already."""
        if not names:
            return
        offered = await self.tools()
        try:
            self._tools = offered | set(await held_loading(self.rt, names, offered))
        except ToolsUnavailable as exc:
            raise _unavailable("The tools service", exc) from exc

    async def knowledge_bases(self) -> set[str]:
        try:
            return {k.id for k in await self.rt.kbs().bases()} | self._held_bases
        except KnowledgeUnavailable as exc:
            raise _unavailable("The knowledge service", exc) from exc

    async def skills(self, skill_ids: list[str]) -> dict[str, Versions]:
        found = await skills(self.rt).published_versions(skill_ids)
        return {k: Versions(published, serving) for k, (published, serving) in found.items()}

    async def guardrails(self, guardrail_ids: list[str]) -> dict[str, Versions]:
        found = await guardrails(self.rt).published_versions(guardrail_ids)
        return {k: Versions(published, serving) for k, (published, serving) in found.items()}

    async def agent(self, agent_id: str) -> HelperFacts | None:
        reg = registry(self.rt)
        row = await reg.find(agent_id)
        if row is None:
            return None
        served = row.published_version or row.version
        held = doc.exported((await reg.version(agent_id, served)).spec, agent_id).get("agents") or []
        helpers = frozenset(str(cast(Json, h)["id"]) for h in cast(JsonList, held))
        return HelperFacts(team_id=row.team_id, published=row.published_version is not None, helpers=helpers)

    async def sections(self) -> SectionList:
        return await instruction_sections.effective(InstructionSections(self.rt.db))

    async def aliases(self) -> set[str]:
        assert self.rt.model_aliases is not None
        try:
            return set(await chat_aliases(self.rt.model_aliases))
        except ModelsUnavailable as exc:
            raise _unavailable("The models service", exc) from exc


async def _explained(rt: Runtime, raw: Json, problems: list[doc.Problem]) -> list[doc.Problem]:
    """`problems`, with each workflow grant the team is not offered saying why, as the registry does (paused, never
    published), so the builder knows whether to resume or publish it."""
    tool_ids = cast(list[object], raw.get("toolIds") or [])
    out: list[doc.Problem] = []
    for p in problems:
        i = p.path.removeprefix("/toolIds/")
        t = tool_ids[int(i)] if p.code == "unknown_tool" and i.isdigit() and int(i) < len(tool_ids) else None
        if isinstance(t, str) and t.startswith("workflow:") and (why := await refusal(rt, t.removeprefix("workflow:"))):
            out.append(doc.Problem(p.path, why.code, f"{why.message} An agent cannot be granted it."))
        else:
            out.append(p)
    return out


def _refuse(problems: list[doc.Problem]) -> Unprocessable:
    first = problems[0]
    more = f" and {len(problems) - 1} more" if len(problems) > 1 else ""
    return Unprocessable(
        f"The spec breaks a rule at {first.path or '/'}: {first.message}{more}",
        code="spec_invalid",
        details={"problems": cast(JsonList, [p.wire() for p in problems])},
    )


async def _labels(rt: Runtime) -> dict[str, str]:
    """The workspace list's menu labels: what heads a brief section stored without a name, as the SDKs head it."""
    return menu_labels(await instruction_sections.effective(InstructionSections(rt.db)))


async def spec_problems(rt: Runtime, row: AgentRow, stored: Json) -> list[doc.Problem]:
    """What a stored version breaks of the spec's rules now: the publish asks this, since a helper, skill or tool the
    draft named when it was saved may have gone since.
    Headings play no part in a problem, so the list's labels are not read."""
    exported = doc.exported(stored, row.id)
    records = RouteRecords(rt)
    await records.keep_loading([str(t) for t in json_list(exported.get("toolIds"))])
    found = await checks.check(exported, records, team_id=row.team_id, agent_id=row.id, aliases=False)
    return found.problems


async def _view(rt: Runtime, me: Principal, agent_id: str, version: int | None = None) -> SpecView:
    """The version as its document. The read-only `governance` block joins it here and nowhere else, so what a check,
    a comparison and a save read never holds it. The tools' classes are asked for before the one transaction."""
    directory = await directory_if_read(rt)
    async with isolation.request_transaction():
        reg = registry(rt)
        row = await reg.row(agent_id)
        n = version if version is not None else row.version
        v = await reg.version(agent_id, n)
        flags = await rights(lambda action: changeable(rt, me, agent_id, action))
        document = doc.exported(v.spec, agent_id, await _labels(rt))
    held = [str(t) for t in json_list(v.spec.get("toolIds"))]
    return SpecView(
        agent_id=agent_id,
        version=n,
        digest=digest_of(v.spec),
        status="published" if v.published_at is not None else "draft",
        spec={**document, "governance": exported_governance(me, row, held, directory)},
        can_edit=flags["canEdit"],
    )


@router.get("/loops", response_model=Envelope[list[LoopKindOut]])
async def list_loops(_me: Reader) -> JSONResponse:
    """The loop kinds an agent can run, each with its settings form as JSON Schema, and whether this release runs it.
    The same list for every caller: no record is read."""
    out = [
        LoopKindOut(
            kind=k.kind,
            name=k.name,
            description=k.description,
            when_to_use=k.when_to_use,
            settings_schema=k.settings_schema,
            requires=cast("list[Requirement]", list(k.requires)),
            available=k.later is None,
            unavailable_reason=k.later,
        ).model_dump(mode="json", by_alias=True)
        for k in loop_kinds.KINDS
    ]
    return ok(out)


@router.get("/{agent_id}/spec", response_model=Envelope[SpecView])
async def read_spec(
    rt: Rt, me: Reader, agent_id: str, version: Annotated[int | None, Query(ge=1)] = None
) -> JSONResponse:
    """The agent as a spec document: the newest version, or `version`. Its `governance` block (owner, sponsor and data
    class) is there to read: a save ignores it. The CLI writes the document as YAML."""
    return ok((await _view(rt, me, agent_id, version)).model_dump(by_alias=True))


@router.get("/{agent_id}/helpers", response_model=Envelope[list[HelperView]])
async def list_helpers(rt: Rt, me: Reader, _: Tx, agent_id: str) -> JSONResponse:
    """The agents the newest version may ask or hand over to, in the spec's order, each joined with its name, team
    and live version. A helper in a team where the caller may not view agents is named only by its team."""
    reg = registry(rt)
    row = await reg.row(agent_id)
    held = cast(JsonList, doc.exported((await reg.version(agent_id, row.version)).spec, agent_id).get("agents") or [])
    wanted = [cast(Json, h) for h in held]
    found = await reg.helpers({str(h["id"]) for h in wanted})
    out: list[Json] = []
    for h in wanted:
        hid = str(h["id"])
        base = HelperView(
            id=hid, use=cast(Literal["tool", "handoff"], h.get("use")), version=cast(int | None, h.get("version"))
        )
        got = found.get(hid)
        if got is None:
            view = base.model_copy(update={"missing": True})
        elif not may_open_helper(me, got.team_id or None):
            view = base.model_copy(update={"hidden": True, "team_id": got.team_id or None})
        else:
            view = base.model_copy(
                update={
                    "team_id": got.team_id or None,
                    "name": got.name,
                    "role": got.role,
                    "live_version": got.published_version,
                }
            )
        out.append(view.model_dump(by_alias=True))
    return ok(out)


@router.post("/spec/validate", response_model=Envelope[SpecCheck])
async def validate_spec(rt: Rt, me: Cl, body: SpecIn) -> JSONResponse:
    """Every rule a save checks, with nothing saved: `ok` and each problem with its JSON pointer. The team is the one
    the request acts in."""
    if not me.team_id:
        raise ValidationFailed("Choose a team with the X-Team-Id header.", code="team_required")
    found = await checks.check(body.spec, RouteRecords(rt), team_id=me.team_id, agent_id=None)
    # What the caller may not grant is listed with the rest, so an upload shows it before Create is pressed.
    refused = grant_problems(me, me.team_id, found.spec, {}) if found.spec is not None else []
    return ok(
        {
            "ok": found.ok and not refused,
            "problems": [p.wire() for p in [*found.problems, *refused]],
            "summary": doc.summary(found.spec) if found.spec is not None else None,
        }
    )


async def _checked_model_settings(rt: Runtime, alias: str, wanted: dict[str, float | int | str]) -> Json:
    """`wanted` when every knob is one the alias's model takes, in its range; else 422 `model_setting_invalid` naming
    the first knob it breaks. The models service fits each call again, since the alias can later move models."""
    if not wanted:
        return {}
    if not alias:
        raise Unprocessable("Model settings apply to the agent's model alias; pick one first.", code="no_model_alias")
    assert rt.model_aliases is not None
    held = await rt.model_aliases.knobs(alias)
    model = str(held.get("modelId") or alias)
    if (why := model_setting_problem(wanted, cast(Json, held["knobs"]), model)) is not None:
        raise Unprocessable(why, code="model_setting_invalid", details={"alias": alias})
    return dict(wanted)


def _check_widget_tools(spec: Json) -> None:
    """Every tool a pinned widget's buttons ask for is one the version grants (422 naming it), so a widget never offers
    an action the agent cannot take; the same holds when a tool is taken away from an agent that pins such a widget."""
    granted = set(cast(list[str], spec.get("toolIds") or []))
    for pin in cast(list[Json], spec.get("widgetPins") or []):
        missing = [t for t in required_tools(pin["tree"]) if t not in granted]
        if missing:
            raise Unprocessable(
                f"The {pin['name']} widget needs {', '.join(missing)}; grant {'it' if len(missing) == 1 else 'them'} "
                "first, or choose another widget.",
                code="widget_needs_tool",
                details={"widgetId": pin["widgetId"], "tools": missing},
            )


def _ids_of(values: object, key: str = "id") -> list[str]:
    out: list[str] = []
    for v in cast(list[object], values or []):
        out.append(str(cast(Json, v).get(key) or "") if isinstance(v, dict) else str(v))
    return out


# What a spec may grant and the cell its author needs for each, read by the save routes' check and by the drafter's
# offers, so the two cannot disagree. Hooks are a security admin's (they run on every turn); a sandbox host is a tool
# builder's, as setting an app's address is; raising the budget ceiling is a publisher's.
GRANTS: dict[str, tuple[str, str]] = {
    "tools": ("tools", "view"),
    "knowledge": ("knowledge", "view"),
    "skills": ("skills", "view"),
    "guardrails": ("guardrails", "view"),
    "helpers": ("chat", "run"),
    "hooks": ("secrets_egress", "manage"),
    "hosts": ("tools", "create"),
    "budget": ("agents", "publish"),
}


def may_grant(me: Principal, kind: str, team: str | None) -> bool:
    area, action = GRANTS[kind]
    return _holds(me, area, action, team)


def _granted(spec: doc.AgentSpec, kept: Json) -> list[tuple[str, str, list[str], list[str]]]:
    """Each list a spec grants from, as (kind, path, named, held): the ids it names and the ids the newest version
    already holds there."""
    rules = isinstance(spec.guardrails, doc.GuardrailSet)
    kept_rules = kept.get("guardrails")
    kept_hooks = cast(Json, kept.get("hooks") or {})
    kept_box = cast(Json, kept.get("sandbox") or {})
    kept_hosts = _ids_of(cast(Json, kept_box.get("network") or {}).get("allow"))
    for grant in cast(list[object], kept_box.get("secrets") or []):
        if isinstance(grant, dict):
            kept_hosts += _ids_of(cast(Json, grant).get("hosts"))
    out: list[tuple[str, str, list[str], list[str]]] = [
        ("tools", "/toolIds", list(spec.tool_ids or []), _ids_of(kept.get("toolIds"))),
        ("knowledge", "/collections", list(spec.collections or []), _ids_of(kept.get("collections"))),
        (
            "skills",
            "/skills",
            [s.id if isinstance(s, doc.SkillRef) else s for s in spec.skills or []],
            _ids_of(kept.get("skills")),
        ),
        (
            "guardrails",
            "/guardrails/rules" if rules else "/guardrails",
            [g.id for g in doc.guardrail_refs(spec)],
            _ids_of(cast(Json, kept_rules).get("rules") if isinstance(kept_rules, dict) else kept_rules),
        ),
        ("helpers", "/agents", [a.id for a in spec.agents or []], _ids_of(kept.get("agents"))),
    ]
    if spec.hooks is not None:
        for key, field in (
            ("beforeModel", spec.hooks.before_model),
            ("afterModel", spec.hooks.after_model),
            ("beforeTool", spec.hooks.before_tool),
            ("afterTool", spec.hooks.after_tool),
        ):
            out.append(("hooks", f"/hooks/{key}", list(field or []), _ids_of(kept_hooks.get(key))))
    if spec.sandbox is not None:
        allow = spec.sandbox.network.allow if spec.sandbox.network else []
        out.append(("hosts", "/sandbox/network/allow", list(allow), kept_hosts))
        for i, grant in enumerate(spec.sandbox.secrets):
            if isinstance(grant, doc.SecretGrant):
                out.append(("hosts", f"/sandbox/secrets/{i}/hosts", list(grant.hosts), kept_hosts))
    return out


def _held_ceiling(kept: Json) -> float | None:
    budget = cast(Json, cast(Json, kept.get("limits") or {}).get("budget") or {})
    value = budget.get("ceilingUsd")
    return float(cast(float, value)) if value is not None else None


def grant_problems(me: Principal, team: str, spec: doc.AgentSpec, held: Json) -> list[doc.Problem]:
    """What the spec grants that its author may not: each id it adds to a list in `GRANTS` needs that kind's cell in
    the agent's team, and a budget ceiling above the one the newest version holds needs the budget cell, so a draft,
    an upload or a hand-written spec never grants more than the person saving it could set by hand. What the newest
    version already holds stays, so a person who may edit but not grant still saves the other tabs. A helper must
    already be an agent of the same team (the spec check's `helper_other_team`), so its team is the agent's. A
    service token is decided on its scopes, which carry only the cells of the person it acts for."""
    kept = doc.exported(held, "held") if held else {}
    out: list[doc.Problem] = []
    for kind, path, named, had in _granted(spec, kept):
        added = [(i, x) for i, x in enumerate(named) if x not in set(had)]
        if added and not may_grant(me, kind, team):
            area, action = GRANTS[kind]
            out.extend(
                doc.Problem(f"{path}/{i}", "grant_refused", f"Your role cannot grant {x}: it needs {area}.{action}.")
                for i, x in added
            )
    ceiling = spec.limits.budget.ceiling_usd if spec.limits and spec.limits.budget else None
    was = _held_ceiling(kept)
    if ceiling is not None and (was is None or ceiling > was) and not may_grant(me, "budget", team):
        area, action = GRANTS["budget"]
        out.append(
            doc.Problem(
                "/limits/budget/ceilingUsd",
                "grant_refused",
                f"Your role cannot raise the budget ceiling to {ceiling} USD: it needs {area}.{action}.",
            )
        )
    return out


async def _stored_from(rt: Runtime, me: Principal, spec: doc.AgentSpec, raw: Json, held: Json, *, team: str) -> Json:
    """The version to store: the document mapped onto today's keys, with each skill, guardrail and widget it names
    snapshotted as the console's attach does. 403 `grant_refused` naming each part the author may not grant."""
    if refused := grant_problems(me, team, spec, held):
        raise Forbidden(
            f"The spec grants what your role cannot at {refused[0].path}: {refused[0].message}",
            code="grant_refused",
            details={"problems": cast(JsonList, [p.wire() for p in refused])},
        )
    at = now_iso()
    grants: Json = {"toolIds": list(spec.tool_ids or []), "collections": list(spec.collections or []), "skillPins": []}
    for s in spec.skills or []:
        ref = s if isinstance(s, doc.SkillRef) else doc.SkillRef(id=s)
        version = ref.version or (await skills(rt).row(ref.id)).published_version or 0
        pins = await pin_skill(rt, cast(StoredSpec, grants), ref.id, version, by=me.email, at=at, fresh=False)
        grants["skillPins"] = cast(JsonList, pins)
    skill_pins = cast(list[Json], grants["skillPins"])
    wanted: list[Json] = []
    for ref_g in doc.guardrail_refs(spec):
        wanted.append({"guardrailId": ref_g.id, "version": ref_g.version or 0, "enabled": ref_g.enabled})
    guardrail_pins = await resolve_pins(rt, wanted, cast(list[Json], held.get("guardrailPins") or []))
    widget_pins: list[Json] = []
    for w in spec.widgets.pins if spec.widgets is not None else []:
        found = await published_widget(rt, w.id, w.version)
        if found is None:
            raise Unprocessable(f"No published widget {w.id}.", code="unknown_widget")
        widget_pins.append(found.model_dump(by_alias=True, exclude={"sample"}))
    resolved = doc.Resolved(
        skill_pins=skill_pins, guardrail_pins=cast(list[Json], guardrail_pins), widget_pins=widget_pins
    )
    listing = await instruction_sections.effective(InstructionSections(rt.db))
    stored = doc.to_stored(spec, raw, resolved, kept=held, headings=headings(listing))
    if "limits" in stored:
        check_limits(limits_of(stored), stored)
    _check_widget_tools(stored)
    check_pins_hold(cast(StoredSpec, stored))
    own = str(stored.get("model") or "") or rt.settings.model_alias
    settings = dict(cast(dict[str, float | int | str], stored.get("modelSettings") or {}))
    if settings:
        await _checked_model_settings(rt, own, settings)
    assert rt.model_aliases is not None
    await check_temperature_range(rt.model_aliases, stored, rt.settings.model_alias, at_publish=False)
    return stored


async def stored_for_new(rt: Runtime, me: Principal, team_id: str, raw: Json) -> Json:
    """A new agent's first version from its document, refused as a save refuses it."""
    found = await checks.check(raw, RouteRecords(rt), team_id=team_id, agent_id=None)
    if found.problems or found.spec is None:
        raise _refuse(await _explained(rt, raw, found.problems))
    return await _stored_from(rt, me, found.spec, raw, {}, team=team_id)


@router.put("/{agent_id}/spec", response_model=Envelope[SpecView])
async def save_spec(rt: Rt, me: Cl, agent_id: str, body: SpecSave) -> JSONResponse:
    """Saves the document as the agent's draft. 422 `spec_invalid` naming each broken rule, 409 `stale_base` when
    `baseVersion` and `baseDigest` are not the newest copy, 503 `dependency_unavailable` when a lookup cannot answer;
    nothing is saved in any of them."""
    row = await changeable(rt, me, agent_id, "edit")
    if body.base_version is None or body.base_digest is None:
        raise ValidationFailed(
            "Name the copy the spec was made from: baseVersion and baseDigest.", code="base_required"
        )
    reg = registry(rt)
    newest = await reg.version(agent_id, row.version)
    base = (body.base_version, body.base_digest)
    refuse_stale(base, row.version, digest_of(newest.spec), saved_by=newest.saved_by, saved_at=newest.saved_at)
    held = dict(newest.spec)
    raw = doc.without_removed_pins(body.spec, [str(t) for t in json_list(held.get("toolIds"))])
    found = await checks.check(raw, RouteRecords(rt, held), team_id=row.team_id, agent_id=agent_id)
    if found.problems or found.spec is None:
        raise _refuse(await _explained(rt, raw, found.problems))
    stored = await _stored_from(rt, me, found.spec, raw, held, team=row.team_id)
    # The store compares the base again under its row lock, so a save landing during the lookups is refused too.
    n = await reg.save(agent_id, stored, by=me.email, note=body.note or "", base=base)
    return ok((await _view(rt, me, agent_id, n)).model_dump(by_alias=True))


@router.post("/{agent_id}/spec/diff", response_model=Envelope[SpecDiff])
async def diff_spec(rt: Rt, _: Reader, agent_id: str, body: SpecDiffIn) -> JSONResponse:
    """What saving `spec` would change against the newest draft or the live version, as JSON pointer changes."""
    reg = registry(rt)
    row = await reg.row(agent_id)
    against: Literal["draft", "live"] = body.against
    n = row.version if against == "draft" else row.published_version
    if n is None:
        raise Conflict("This agent has never been published, so there is no live version.", code="not_published")
    spec, problems = doc.parse(body.spec)
    if spec is None:
        raise _refuse(problems)
    current = doc.exported((await reg.version(agent_id, n)).spec, agent_id, await _labels(rt))
    proposed = {"apiVersion": doc.API_VERSION, "id": agent_id, **doc.written(body.spec)}
    return ok({"against": against, "version": n, "changes": doc.diff(current, proposed)})


def _holds(me: Principal, area: str, action: str, team: str | None) -> bool:
    try:
        can(caller_of(me), area, action, team=team, what=area)
    except Forbidden:
        return False
    return True


async def _drafting_team(rt: Runtime, me: Principal, agent_id: str | None) -> str:
    """The team a draft or try acts for: an agent the caller may edit, or a new agent of the acting team, which needs
    agents.create there."""
    if agent_id is not None:
        return (await changeable(rt, me, agent_id, "edit")).team_id
    if not me.team_id:
        raise ValidationFailed(
            "Choose a team with the X-Team-Id header; an agent belongs to one team.", code="team_required"
        )
    require_builder(me, area="agents", team_id=me.team_id, action="create", what="an agent")
    return me.team_id


def _no_model(rt: Runtime) -> ServiceUnavailable:
    return ServiceUnavailable(
        rt.model_error or "Drafting is unavailable: no model gateway answers. Start from a blank agent.",
        code="model_unavailable",
    )


def _person_key(me: Principal) -> str:
    person = me.sub or me.email or me.name
    return hashlib.sha256(f"{me.tenant_id}:{person}".encode()).hexdigest()[:16]


async def _draft_budget(rt: Runtime, me: Principal, team: str) -> str:
    """A `draft` budget for this request at the model gateway, capped at the builder budget. The person's drafts this
    hour are the budgets of ids `draft:<person>:<hour>:<n>` that exist, so the limit counts per person, whoever their
    team, with no table here; past it, 429 `drafts_limit` with the time drafting returns."""
    assert rt.usage is not None
    limit = rt.settings.agents_drafts_per_hour
    hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    slot = f"draft:{_person_key(me)}:{hour.strftime('%Y%m%d%H')}"
    ids = [f"{slot}:{n}" for n in range(1, limit + 1)]
    try:
        held = {str(r.get("id")) for r in await rt.usage.found(ids)}
    except Exception as exc:
        raise _no_model(rt) from exc
    free = [i for i in ids if i not in held]
    if not free:
        back = hour + timedelta(hours=1)
        raise TooManyRequests(
            f"You have drafted {limit} times this hour; drafting returns at {back.strftime('%H:%M')} UTC.",
            code="drafts_limit",
            retry_after_s=max(1, int((back - datetime.now(UTC)).total_seconds())),
            details={"retryAt": back.isoformat().replace("+00:00", "Z"), "limit": limit},
        )
    cap = Budget(None, None, Decimal(str(rt.settings.agents_builder_budget_usd)))
    await rt.usage.put(free[0], "draft", team, cap)
    return free[0]


async def _offers(rt: Runtime, me: Principal, team: str, agent_id: str | None) -> drafts.Offers:
    """What the person may name in a draft, read once per draft: each kind only where they hold its view cell, and
    helpers only those they may chat with (the check a hand-over makes)."""
    tools: list[drafts.Offer] = []
    if may_grant(me, "tools", team):
        try:
            rows = await known_tools(rt)
        except ToolsUnavailable:
            rows = []
        tools = [
            drafts.Offer(
                str(t["id"]),
                str(t.get("name") or t["id"]),
                str(t.get("description") or ""),
                str(t.get("access") or "read"),
            )
            for t in rows
            if not str(t["id"]).startswith("agent:")
        ]
    knowledge: list[drafts.Offer] = []
    if may_grant(me, "knowledge", team):
        try:
            knowledge = [drafts.Offer(k.id, k.name) for k in await rt.kbs().bases()]
        except KnowledgeUnavailable:
            knowledge = []
    skill_offers: list[drafts.Offer] = []
    if may_grant(me, "skills", team):
        for row, version in await skills(rt).published_in(team):
            content = version.content or {}
            skill_offers.append(
                drafts.Offer(row.id, str(content.get("name") or row.slug), str(content.get("description") or ""))
            )
    rules: list[drafts.Offer] = []
    if may_grant(me, "guardrails", team):
        rules = [drafts.Offer(g.id, g.name, g.kind) for g in await guardrails(rt).pinnable("", 0, 100)]
    reg = registry(rt)
    found = await reg.search_published(None, "", 0, 50, skip=agent_id)
    owners = await reg.tenant_owners({i for i, _, _ in found})
    helpers = [
        drafts.Offer(i, name, role)
        for i, name, role in found
        if i in owners and (not owners[i] or may_grant(me, "helpers", owners[i]))
    ]
    return drafts.Offers(tools, knowledge, skill_offers, rules, helpers)


async def _drafter_turn(rt: Runtime, offers: drafts.Offers, message: str, budget_id: str) -> TurnResult:
    assert rt.ports is not None
    settings = AgentSettings(
        agent_id="builder",
        version=1,
        instructions=[PromptFragment(drafts.SYSTEM)],
        model_alias=rt.settings.agents_builder_alias,
        max_tool_calls=None,
        max_steps=rt.settings.agents_builder_max_steps,
        max_builtin_calls=0,
        redact_pii=False,
        tool_rules=rt.catalog.tool_rules,
    )
    req = turn_request(
        settings=settings,
        tools=drafts.search_grants(),
        ask=message,
        ids=TurnIds(turn_id=new_id("turn"), run_id=new_id("run")),
        bases=Bases(),
        differ=Differences(output_schema=drafts.SCHEMA),
    )
    ports = replace(rt.ports, tools=drafts.DrafterTools(offers))
    result: TurnResult | None = None
    # The draft's calls name its own budget and replay key, so the gateway stops it at the builder's cap.
    with step_calls(f"{budget_id}:drafter:{req.turn_id}"), spending_from(budget_id):
        async for event in run_turn(req, ports):
            if isinstance(event, TurnFinished):
                result = event.result
    assert result is not None, "run_turn always ends with TurnFinished"
    return result


PARTIAL_STOPS = ("max_steps", "max_tool_calls", "budget_reached", "deadline", "no_output", "schema_error")


@router.post("/spec/draft", response_model=Envelope[SpecDraft])
async def draft_spec(rt: Rt, me: Cl, body: SpecDraftIn) -> JSONResponse:
    """A draft spec from a description, or a revise of `draft`: every part in `accepted` comes back as given, every
    part in `skipped` stays empty, and only records the caller may use are named. Nothing is saved. 403 without
    agents.create (agents.edit with `agentId`), 429 `drafts_limit` past the hourly drafts of one person, 503
    `model_unavailable` when the drafting model cannot answer."""
    team = await _drafting_team(rt, me, body.agent_id)
    if rt.ports is None or rt.usage is None:
        raise _no_model(rt)
    budget_id = await _draft_budget(rt, me, team)
    offers = await _offers(rt, me, team, body.agent_id)
    base: Json = body.draft or {}
    message = drafts.drafter_message(
        body.description, body.message, body.draft, list(body.accepted), list(body.skipped)
    )
    result, answer, spec, parts, found = await _draft_round(
        rt, body, message, team=team, offers=offers, base=base, budget_id=budget_id
    )
    fixable = [p for p in found.problems if drafts.problem_part(p.path) not in body.accepted]
    if fixable and result.stop_reason not in PARTIAL_STOPS and answer:
        # A draft that breaks a spec rule goes back to the drafter once, on the same budget, so the person gets a
        # draft the try and the save accept. A second answer that fails or stops short is dropped: the first draft,
        # with its problems marked, is more use to the person than a 503 or a half draft.
        fix = "Fix these problems and keep the rest: " + "; ".join(f"{p.path}: {p.message}" for p in fixable)
        again = drafts.drafter_message(body.description, fix, spec, list(body.accepted), list(body.skipped))
        try:
            second = await _draft_round(rt, body, again, team=team, offers=offers, base=base, budget_id=budget_id)
        except ServiceUnavailable:
            second = None
        if second is not None and second[0].stop_reason not in PARTIAL_STOPS and second[1]:
            result, answer, spec, parts, found = second
    partial = result.stop_reason in PARTIAL_STOPS or not answer
    sections: list[Json] = []
    for part in parts:
        problems = [p.wire() for p in found.problems if drafts.problem_part(p.path) == part.name]
        status = "needs_change" if problems and part.status == "proposed" else part.status
        sections.append(
            {
                "name": part.name,
                "title": drafts.TITLES[part.name],
                "status": status,
                "why": " ".join(part.notes),
                "patch": cast(JsonValue, part.patch),
                "items": cast(JsonValue, part.items),
                "problems": cast(JsonValue, problems),
            }
        )
    said = str(answer.get("reply") or "")
    reply = f"{drafts.PARTIAL} {said}".strip() if partial else said
    # The gateway meters the drafter's calls; the turn's own count is empty when they run there.
    spent, calls = await rt.usage.spent(budget_id)
    out: Json = {
        "spec": spec,
        "sections": cast(JsonValue, sections),
        "reply": reply[: drafts.REPLY_CHARS],
        "usage": {
            "calls": calls or result.usage.requests,
            "costUsd": str(spent),
            "partial": partial,
            "stopReason": result.stop_reason,
        },
    }
    return ok(out)


async def _draft_round(
    rt: Runtime,
    body: SpecDraftIn,
    message: str,
    *,
    team: str,
    offers: drafts.Offers,
    base: Json,
    budget_id: str,
) -> tuple[TurnResult, Json, Json, list[drafts.Part], checks.Checked]:
    """One drafter turn and what the server rules and the spec check make of its answer."""
    result = await _drafter_turn(rt, offers, message, budget_id)
    if result.error_status is not None and result.error_code != "budget_reached":
        raise _no_model(rt)
    if result.status == "failed" and result.stop_reason == "error":
        raise _no_model(rt)
    output: object = result.output
    answer = cast(Json, output) if isinstance(output, dict) else {}
    proposed = cast(Json, answer.get("spec")) if isinstance(answer.get("spec"), dict) else {}
    why = (
        {str(k): str(v) for k, v in cast(Json, answer.get("why") or {}).items()}
        if isinstance(answer.get("why"), dict)
        else {}
    )
    if not proposed.get("name") and not base.get("name"):
        proposed = {**proposed, "name": "New agent", "role": body.description[:400]}
    spec, parts = drafts.apply_rules(
        proposed,
        base=base,
        accepted=body.accepted,
        skipped=body.skipped,
        offers=offers,
        agent_id=body.agent_id,
        asked=f"{body.description}\n{body.message or ''}",
        why=why,
    )
    records = RouteRecords(rt)
    if body.agent_id:
        await records.keep_loading([str(t) for t in json_list(base.get("toolIds"))])
    found = await checks.check(spec, records, team_id=team, agent_id=body.agent_id)
    return result, answer, spec, parts, found


class _TryTools:
    """A try's tool port: reads go to the tool gateway as the Test panel's do; a write is never sent, and pauses the
    turn where a live one would wait for a person."""

    def __init__(self, inner: ToolExecutor, writes: frozenset[str]) -> None:
        self.inner = inner
        self.writes = writes

    async def execute(self, tool: str, arguments: Json, *, key: str, approval_token: str | None) -> ToolOutcome:
        if tool in self.writes:
            return ToolOutcome(
                False, None, needs_review="A try never sends a write; a live turn waits for approval here."
            )
        return await self.inner.execute(tool, arguments, key=key, approval_token=approval_token)


@router.post("/spec/try", response_model=Envelope[SpecTryOut])
async def try_spec(rt: Rt, me: Cl, body: SpecTryIn) -> JSONResponse:
    """One test turn of an unsaved spec, with no thread kept: writes are never sent, and a hand-over is reported with
    its target and message while the target runs no turn. 422 `spec_invalid` for a spec the save would refuse, 403
    without agents.create, 503 `model_unavailable` when the model cannot answer."""
    team = await _drafting_team(rt, me, None)
    if rt.ports is None or rt.usage is None:
        raise _no_model(rt)
    found = await checks.check(body.spec, RouteRecords(rt), team_id=team, agent_id=None)
    if found.problems or found.spec is None:
        raise _refuse(found.problems)
    stored = await _stored_from(rt, me, found.spec, body.spec, {}, team=team)
    defn = definition_of(found.spec.id or "ag_try", 1, stored)
    names = {i: a.name for i in defn.handoffs if (a := rt.catalog.agent(i)) is not None}
    owners = await registry(rt).tenant_owners(set(names))
    targets = {
        i: n for i, n in names.items() if i in owners and (not owners[i] or _holds(me, "chat", "run", owners[i]))
    }
    rows = {str(t["id"]): str(t.get("access") or "read") for t in await known_tools(rt)}
    writes = frozenset(t for t in defn.tools if rows.get(t, "read") not in ("read", "workflow"))
    assert rt.ports is not None
    budget_id = f"draft-try:{_person_key(me)}:{new_id('try')}"
    await rt.usage.put(
        budget_id, "draft", team, Budget(None, None, Decimal(str(rt.settings.agents_builder_budget_usd)))
    )
    try:
        with step_calls(f"{budget_id}:try"), spending_from(budget_id), asked_by(person_email(me)):
            turn = await defined_turn(rt, defn, body.say, targets=targets, tools=_TryTools(rt.ports.tools, writes))
    except ApiError as exc:
        if exc.status in (403, 404) or exc.status >= 500:
            raise _no_model(rt) from exc
        raise
    events: list[Json] = [
        {"type": "tool_call", "name": c["name"], "status": c["status"], "access": c["access"]}
        for c in cast(list[Json], turn.get("toolCalls") or [])
    ]
    paused = cast(Json | None, turn.get("wouldPause"))
    handoff = cast(Json | None, turn.get("handoff"))
    if paused is not None:
        events.append({"type": "would_pause", **paused})
    if handoff is not None:
        events.append({"type": "handoff", **handoff})
    events.append({"type": "reply", "text": turn.get("reply")})
    out: Json = {
        "events": cast(JsonValue, events),
        "reply": turn.get("reply"),
        "modes": turn.get("modes") or [],
        "wouldPause": paused,
        "handoff": handoff,
    }
    return ok(out)
