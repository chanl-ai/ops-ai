"""POST /v1/team-assistant/app-tools: give the team's assistant an app's read tools, the Turn on window's choice.

An admin turning an app on decides whether the team's assistant gets the app's read tools (app-setup design: on by
default). The read tools are the app's operations the team added and agents may be granted (tools-service's grantable
list, read as this team); the assistant is the team's default agent, or its Ops Assistant when it has set none. The
change is a new version of the assistant, recorded as the admin's and published at once unless the team's publish
policy asks for a review, which the answer says. A draft someone else is editing, or an open review, is never stepped
over: the answer says the assistant is waiting and nothing changes. A paused assistant gets the tools and stays
paused.

No request transaction (`Tx`): the route reads tools-service's operations and the plugins' templates between its
reads and writes, so each store call takes and returns its own connection and none is held while tools-service answers.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypeAlias, cast

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import Field

from ops_access import can
from ops_service_kit import narrow
from ops_service_kit.errors import Conflict, ServiceUnavailable, Unprocessable
from ops_service_kit.http import Envelope, In, Json, JsonList, JsonValue, Out
from ops_service_kit.ids import now_iso
from ops_service_kit.logging import get_logger
from ops_store import isolation

from ...store.agent_registry import digest_of
from ...store.skills import SkillRow
from ...store.team_defaults import TeamDefaults
from ...store.template_copies import TemplateCopies, TemplateCopyRow
from ..agent_registry import AgentSpec, published_settings, registry, save_platform_change
from ..auth import Principal, caller_in, caller_of
from ..deps import Runtime, runtime
from ..envelope import ok
from ..ops_tools import ensure_ops_assistant
from ..skills import pin, skills
from . import templates as template_routes
from .template_types import OfferedTemplate
from .templates import _offered, _skill_content  # pyright: ignore[reportPrivateUsage] - one rule for a copy's content

Rt: TypeAlias = Annotated[Runtime, Depends(runtime)]  # noqa: UP040 - FastAPI reads Annotated aliases
Me: TypeAlias = Annotated[Principal, Depends(caller_in("agents"))]  # noqa: UP040

router = APIRouter(prefix="/v1/team-assistant")
log = get_logger("ops_agents.team_assistant")

GiveState = Literal["given", "in_review", "waiting", "already", "none"]


class AppToolsIn(In):
    # The app's tool modules (its card's moduleIds), whose added read operations the assistant gets.
    module_ids: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(min_length=1, max_length=20)


class AppToolsGiven(Out):
    agent_id: str
    agent_name: str
    # The read tools the assistant now holds from the app, by operation name, including any it held before.
    tools: list[str]
    # The app's skills pinned on the assistant with this change, by name: those whose every tool the team has added
    # (a skill that writes waits until an admin adds its write tool).
    skills: list[str] = Field(default_factory=list[str])
    # given: published at once; in_review: a new version waits on the team's publish review; waiting: someone's draft
    # or an open review comes first, so the assistant is as it was, and the next turn-on gives it what is missing (an
    # app's skill may have taken its new text already); already: it held them all; none: the app has no read tools.
    state: GiveState


async def give_app_tools(rt: Runtime, me: Principal, module_ids: list[str]) -> AppToolsGiven:
    team = me.team_id
    can(caller_of(me), "agents", "edit", team=team, what="the team's assistant")
    reg = registry(rt)
    agent_id = await TeamDefaults(rt.db).agent(team)
    # One that is paused stays the team's default; only none, or one since deleted, makes way for the Ops Assistant.
    if agent_id is None or agent_id not in await reg.tenant_owners({agent_id}):
        agent_id = (await ensure_ops_assistant(rt, team)).id
    directory = rt.directory()
    # Read fresh: the app was turned on moments ago, after the kept list was read.
    if (forget := getattr(directory, "forget", None)) is not None:
        forget()
    ops = await directory.operations()
    wanted = set(module_ids)
    reads = sorted({o.name for o in ops if o.module_id in wanted and o.access == "read"})

    added = {o.name for o in ops if o.module_id in wanted}
    # The app's skills are those that use its tools: a skill naming no tool comes from another plugin the team has
    # on (the starters pack ships many), and pinning those would fill the assistant's twelve skill places.
    shipped = [
        t
        for t in await _shipped(rt, team)
        if t.get("kind") == "skill" and (needs := set(t["requires"]["tools"])) and needs <= added
    ]
    pinned: list[str] = []
    row = await reg.row(agent_id)
    published = row.published_version
    live = dict(await published_settings(rt, agent_id, published)) if published is not None else {}

    def answer(state: GiveState) -> AppToolsGiven:
        # The app's state changed for the team: its apps line is read again on the next turn.
        if rt.apps_line is not None:
            rt.apps_line.forget(team)
        name = str(live.get("name") or agent_id)
        return AppToolsGiven(agent_id=agent_id, agent_name=name, tools=reads, skills=pinned, state=state)

    if not reads and not shipped:
        return answer("none")
    held = [str(t) for t in cast(list[Any], live.get("toolIds") or [])]
    # A skill brings the tools it names, writes included once the team has added them; a write still waits for a
    # person's approval at the gate on every call.
    needed = [*reads, *(str(n) for t in shipped for n in cast(list[Any], t["requires"]["tools"]))]
    # A pin that is not an object raises as reading it did.
    holds = {
        str(p.get("skillId")): p.get("version")
        for p in (narrow.an_object(p, "skill pin") for p in narrow.a_list(live.get("skillPins") or [], "pins"))
    }
    if set(needed) <= set(held) and not await _unpinned(rt, shipped, holds):
        return answer("already")
    if row.version != published or any(r.status == "pending" for r in await reg.requests("agent", agent_id)):
        return answer("waiting")
    spec: Json = {**live, "toolIds": [*held, *dict.fromkeys(t for t in needed if t not in held)]}
    for skill_id, name, version in await _skill_copies(rt, me, team, shipped):
        if holds.get(skill_id) == version:
            continue
        try:
            pins = await pin(rt, cast(AgentSpec, spec), skill_id, version, by=me.actor, at=now_iso())
        except Unprocessable as e:
            if skill_id not in holds:
                raise
            # The team's own version may be deprecated or name what the assistant does not hold: the pin stays.
            log.warning("app_skill_pin_kept", skill=skill_id, version=version, code=e.code)
            continue
        spec["skillPins"] = cast(JsonList, [*pins])
        pinned.append(name)
    if spec == live:
        return answer("already")
    note = f"Given the read tools of {', '.join(module_ids)} when the app was turned on"
    base = (row.version, digest_of(live))
    try:
        given = await save_platform_change(
            rt, row, live, spec, base, team_id=team, by=me.actor, note=note, review_id="app_turn_on"
        )
    except Conflict as e:
        if e.code != "stale_base":
            raise
        pinned.clear()  # someone saved a draft meanwhile: it comes first, as one saved before would
        return answer("waiting")
    return answer("given" if given else "in_review")


async def _shipped(rt: Runtime, team: str) -> list[OfferedTemplate]:
    """The templates of the team's plugins; none when tools-service cannot list them, so the tools are still given and
    the skills follow on the next turn-on."""
    if rt.tool_reviews is None:
        return []
    try:
        return cast(list[OfferedTemplate], await _offered(rt, team))
    except ServiceUnavailable:
        log.warning("app_skills_unlisted", team=team)
        return []


async def _unpinned(rt: Runtime, shipped: list[OfferedTemplate], holds: dict[str, JsonValue]) -> list[OfferedTemplate]:
    """The app's skills whose live copy the assistant does not pin (`holds`, skill id to pinned version), or whose copy
    the app's template has since changed."""
    copies = TemplateCopies(rt.db)
    out: list[OfferedTemplate] = []
    for t in shipped:
        held = await copies.live(str(t["source"]), str(t["id"]))
        if (
            held is None
            or holds.get(held.record_id) != _live(await skills(rt).row(held.record_id))
            or await _stale(rt, held, t)
        ):
            out.append(t)
    return out


def _live(row: SkillRow) -> int:
    """The version of a skill an assistant pins."""
    return row.published_version or row.version


async def _newest_digest(rt: Runtime, skill_id: str) -> tuple[int, str | None]:
    row = await skills(rt).row(skill_id)
    found = await skills(rt).version(skill_id, row.version)
    return row.version, (found.digest if found else None)


async def _stale(rt: Runtime, held: TemplateCopyRow, t: OfferedTemplate) -> bool:
    """Whether the team's copy was made from a template body the app has since changed, and the team has not edited
    the copy since, so taking the app's text overwrites nothing of theirs. A copy made with no record digest counts as
    edited once it has a version past its first."""
    if not t.get("digest") or held.digest == t.get("digest"):
        return False
    version, newest = await _newest_digest(rt, held.record_id)
    kept = held.record_digest
    return newest == kept if kept else version == 1


async def _skill_copies(
    rt: Runtime, me: Principal, team: str, shipped: list[OfferedTemplate]
) -> list[tuple[str, str, int]]:
    """The team's published copy of each of the app's skills, made on first turn-on as the template install makes a
    copy, through the skill's content checks; published at once, since the admin turning the app on chose to give it
    to the assistant. A name the team already uses takes a number, as a slug is unique within its team. A copy the
    app's template has since changed, and the team has not edited, takes the new text as its next published version
    (the plugin's update reaches the assistant); each entry is (skill id, name, version to pin)."""
    copies, out = TemplateCopies(rt.db), list[tuple[str, str, int]]()
    for t in shipped:
        source, tid, version = str(t["source"]), str(t["id"]), int(t["version"])
        held = await copies.live(source, tid)
        if held is not None:
            sid = held.record_id
            row = await skills(rt).row(sid)
            newest = (await skills(rt).versions(sid))[0]
            now = newest.content
            # A skill row holds no name of its own; the newest version's content names it.
            name = str(now.get("name") or tid)
            if not await _stale(rt, held, t):
                out.append((sid, name, _live(row)))
                continue
            kbs = [str(k) for k in narrow.a_list(now.get("knowledgeBases") or [], "knowledgeBases")]
            content = await _skill_content(rt, team, t, name, kbs)
            note = f"Update from {cast(Json, t.get('plugin') or {}).get('title') or source}"
            async with isolation.request_transaction():  # renewed whole, or left as it was to renew next time
                n = await skills(rt).save_draft(
                    sid, content, by=me.actor, note=note, base=(newest.version, newest.digest)
                )
                await skills(rt).publish(sid, n, by=me.actor, review_id="app_turn_on")
                await copies.updated(
                    held.id, version=version, digest=t.get("digest"),
                    record_digest=(await _newest_digest(rt, sid))[1], base=template_routes.copy_base("skill", content),
                )  # fmt: skip
            out.append((sid, name, n))
            continue
        base = str((t.get("body") or {}).get("name") or t["title"])
        for n in range(1, 10):
            name = base if n == 1 else f"{base} {n}"
            content = await _skill_content(rt, team, t, name, [])
            try:
                async with isolation.request_transaction():  # a copy that is not live is never left behind
                    sid = await skills(rt).create(
                        content, owner_team=team, team_id=team, origin="imported", by=me.actor
                    )
                    await skills(rt).publish(sid, 1, by=me.actor, review_id="app_turn_on")
            except Conflict as e:
                if e.code == "name_taken":
                    continue
                raise
            await copies.add(
                team_id=team,
                kind="skill",
                record_id=sid,
                source=source,
                template_id=tid,
                version=version,
                by=me.actor,
                digest=t.get("digest"),
                record_digest=(await _newest_digest(rt, sid))[1],
                base=template_routes.copy_base("skill", content),
            )
            out.append((sid, name, 1))
            break
    return out


@router.post("/app-tools", name="give_assistant_tools", tags=["agents"], response_model=Envelope[AppToolsGiven])
async def give_assistant_app_tools(rt: Rt, me: Me, body: AppToolsIn) -> JSONResponse:
    """Gives the team's assistant an app's read tools, as a new version recorded as the caller's: someone who may edit
    the team's agents. Says whether it was published at once, waits on a review, or waits on someone's draft."""
    return ok((await give_app_tools(rt, me, body.module_ids)).model_dump(by_alias=True))
