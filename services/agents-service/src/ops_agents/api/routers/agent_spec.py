"""/v1/agents/.../spec: an agent as one document (docs/design/agents-v2/agent-spec-file.md), read, saved, checked and
compared, one route per job. The document is mapped onto the stored agent version (ops_agents.domain.agent_spec), so
the console's editor keeps reading and saving the same version.

Every route that names an agent reads its row first, so another tenant's or a deleted agent answers 404 before the
body is looked at. A save asks tools-service, kb-service and models-service with nothing open, and is refused (503
`dependency_unavailable`) rather than saved unchecked when one cannot answer.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypeAlias, cast

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from ops_agent_kernel import loop_kinds
from ops_agent_kernel.layout import required_tools
from ops_agents.activities.agent_limits import check_limits, limits_of
from ops_agents.activities.knowledge import KnowledgeUnavailable
from ops_agents.activities.tool_directory import ToolsUnavailable
from ops_agents.app import agent_spec as checks
from ops_agents.app import instruction_sections
from ops_agents.app.agent_spec import HelperFacts, Versions
from ops_agents.app.instruction_sections import SectionList, headings
from ops_agents.domain import agent_spec as doc
from ops_contracts.loops import LoopKindOut, Requirement
from ops_identity.fastapi import Tx
from ops_service_kit.errors import Conflict, ServiceUnavailable, Unprocessable, ValidationFailed
from ops_service_kit.http import Envelope, Json, JsonList
from ops_service_kit.ids import now_iso

from ...store.agent_registry import AgentRow, digest_of, refuse_stale
from ...store.instruction_sections import InstructionSections
from ..agent_registry import AgentSpec as StoredSpec
from ..agent_registry import registry
from ..agent_spec_schemas import HelperView, SpecCheck, SpecDiff, SpecDiffIn, SpecIn, SpecSave, SpecView
from ..auth import Principal, caller, caller_in, reader_of
from ..chat_threads import may_open_helper
from ..child_runs import refusal
from ..deps import Runtime, runtime
from ..envelope import ok
from ..guardrails import guardrails, resolve_pins
from ..model_aliases import ModelsUnavailable, chat_aliases, model_setting_problem
from ..rights import rights
from ..skills import check_pins_hold, skills
from ..skills import pin as pin_skill
from ..widgets import published as published_widget
from .agents import changeable
from .tool_catalog import known_tools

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


async def spec_problems(rt: Runtime, row: AgentRow, stored: Json) -> list[doc.Problem]:
    """What a stored version breaks of the spec's rules now: the publish asks this, since a helper, skill or tool the
    draft named when it was saved may have gone since."""
    exported = doc.exported(stored, row.id)
    found = await checks.check(exported, RouteRecords(rt), team_id=row.team_id, agent_id=row.id, aliases=False)
    return found.problems


async def _view(rt: Runtime, me: Principal, agent_id: str, version: int | None = None) -> SpecView:
    reg = registry(rt)
    row = await reg.row(agent_id)
    n = version if version is not None else row.version
    v = await reg.version(agent_id, n)
    flags = await rights(lambda action: changeable(rt, me, agent_id, action))
    return SpecView(
        agent_id=agent_id,
        version=n,
        digest=digest_of(v.spec),
        status="published" if v.published_at is not None else "draft",
        spec=doc.exported(v.spec, agent_id),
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
    rt: Rt, me: Reader, _: Tx, agent_id: str, version: Annotated[int | None, Query(ge=1)] = None
) -> JSONResponse:
    """The agent as a spec document: the newest version, or `version`, read in one request transaction. The CLI
    writes it as YAML."""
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
    return ok(
        {
            "ok": found.ok,
            "problems": [p.wire() for p in found.problems],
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
    if (why := model_setting_problem(wanted, cast(Json, held["knobs"]))) is not None:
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


async def _stored_from(rt: Runtime, me: Principal, spec: doc.AgentSpec, raw: Json, held: Json) -> Json:
    """The version to store: the document mapped onto today's keys, with each skill, guardrail and widget it names
    snapshotted as the console's attach does."""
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
    if settings := cast(dict[str, float | int | str], stored.get("modelSettings") or {}):
        await _checked_model_settings(rt, str(stored.get("model") or "") or rt.settings.model_alias, settings)
    return stored


async def stored_for_new(rt: Runtime, me: Principal, team_id: str, raw: Json) -> Json:
    """A new agent's first version from its document, refused as a save refuses it."""
    found = await checks.check(raw, RouteRecords(rt), team_id=team_id, agent_id=None)
    if found.problems or found.spec is None:
        raise _refuse(await _explained(rt, raw, found.problems))
    return await _stored_from(rt, me, found.spec, raw, {})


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
    found = await checks.check(body.spec, RouteRecords(rt, held), team_id=row.team_id, agent_id=agent_id)
    if found.problems or found.spec is None:
        raise _refuse(await _explained(rt, body.spec, found.problems))
    stored = await _stored_from(rt, me, found.spec, body.spec, held)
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
    current = doc.exported((await reg.version(agent_id, n)).spec, agent_id)
    proposed = {"apiVersion": doc.API_VERSION, "id": agent_id, **doc.written(body.spec)}
    return ok({"against": against, "version": n, "changes": doc.diff(current, proposed)})
