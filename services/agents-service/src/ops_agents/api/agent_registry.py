"""The agent registry: agents as rows with immutable versions, a published pointer and publish requests.

Every save is a new version holding the whole spec (instructions, model, tools, knowledge bases, guardrails). The
published pointer names the version the runtime serves: publishing it puts that version's definition in the catalogue,
where chat and the agent graphs read agents, and compiles the agent's own one-node graph, `agent:<id>`. Drafts never
reach the catalogue, so editing an agent changes nothing live until a publish.

Publish requests are shared with workflows (`kind`). Whether one is approved as it is made or waits for a reviewer is
the team's publish policy (api/publish_policy.py).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NotRequired, Required, TypedDict, cast

from ops_access import can
from ops_agent_kernel.layout import required_tools
from ops_agents.activities.agent_limits import limits_of
from ops_agents.activities.agent_limits import wire as wire_limits
from ops_agents.activities.catalog import (
    AgentDefinition,
    Catalog,
    Fragment,
    GuardrailRule,
    SkillPinRule,
    SpecLoop,
    WidgetPinRule,
)
from ops_contracts.agent_settings import DOCUMENT_KEY
from ops_service_kit.errors import Conflict, NotFound, Unprocessable
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import an_object, json_list, json_object
from ops_store import isolation

from ..activities.gateway import TEST
from ..app import agent_brief
from ..domain.agent_spec import pins_following_grants
from ..store.agent_registry import (
    DELETED_RECORD,
    AgentRegistry,
    AgentRow,
    AgentVersionRow,
    PublishRequestRow,
    changes_between,
    digest_of,
)
from ..store.graphs import KIND, GraphStore
from ..store.tenancy import SERVE_PUBLISHED
from ..store.versioned import change_list
from .auth import Principal, caller_of
from .deps import Runtime
from .review_text import requester

# The team that owns every seeded agent and workflow: Operations, under the id platform-service's dev seed gives it, so
# agents-service, tools-service and platform-service name it the same way and no seed carries a placeholder team.
log = get_logger("ops_agents.agent_registry")
SEED_TEAM = "team_ops"


class AgentCaps(TypedDict, total=False):
    """A version's `guardrails`: the caps a turn and a conversation run under."""

    redactPii: bool
    maxToolCallsPerTurn: int | None
    maxModelCallsPerTurn: int | None
    maxModelCallsPerConversation: int | None
    maxCostPerConversation: float | None
    whenUnsure: str
    blockedTopics: list[str]


class AgentMemory(TypedDict):
    enabled: bool
    kinds: list[str]


class AgentWidgets(TypedDict, total=False):
    compose: bool
    perTurn: int | None


class GuardrailPin(TypedDict, total=False):
    """A spec's `guardrailPins` entry: the pinned guardrail version, as resolved when the version was saved."""

    guardrailId: Required[str]
    version: Required[int]
    name: Required[str]
    topics: Required[list[str]]
    enabled: bool


class WidgetPin(TypedDict, total=False):
    widgetId: Required[str]
    version: Required[int]
    name: Required[str]
    tree: JsonValue


class SkillPin(TypedDict):
    """A spec's `skillPins` entry: what an agent version keeps of a pinned skill version (`skills.snapshot`), so the
    runtime serves it with no lookup. `refusal`, `parts`, `inputs` and the steps only when the skill version has
    them."""

    skillId: str
    version: int
    name: str
    slug: str
    useWhen: str
    loading: str
    instructions: str
    guardrails: list[str]
    refusal: NotRequired[str]
    toolIds: list[str]
    knowledgeBases: list[str]
    tokens: int
    parts: NotRequired[list[Json]]
    inputs: NotRequired[list[Json]]
    # The skill's steps and endings (ops_contracts.skill_run.SkillProgram, as stored); only on a skill with steps.
    notWhen: NotRequired[str]
    steps: NotRequired[list[Json]]
    exit: NotRequired[dict[str, str]]
    returns: NotRequired[list[Json]]
    success: NotRequired[list[str]]
    # The skill was written as text, so its publish rule is the text's (app/skill_content.py, `unrunnable`).
    fromText: NotRequired[bool]
    attachedBy: str
    attachedAt: str


class AgentSpec(TypedDict, total=False):
    """An agent version's stored `spec`, as this module reads it. A view of the stored document (cast, never
    rebuilt), so a version saved before a key existed reads exactly as it did."""

    name: Required[str]
    role: Required[str]
    model: Required[str]
    channels: list[str]
    instructions: str
    fragments: list[Json]
    toolIds: list[str]
    collections: list[str]
    allTeamKnowledgeBases: bool
    accounts: dict[str, str]
    suggestions: list[str]
    guardrails: AgentCaps
    guardrailPins: list[GuardrailPin]
    skillPins: list[SkillPin]
    widgetPins: list[WidgetPin]
    widgets: AgentWidgets
    memory: AgentMemory
    skillMenu: Literal["team", "attached", "off"]
    # An agent written as a brief (app/agent_brief.py). All three are absent on a version saved before the brief,
    # which is served from `instructions` exactly as it was.
    brief: Json
    promptMode: Literal["brief", "full"]
    patterns: Json
    # The never rules' heading when the workspace's list renamed it at the save; absent means the default.
    neverHeading: str
    # The model settings by knob name, checked against the alias's knobs when saved; absent is none.
    modelSettings: dict[str, JsonValue]


# A new agent's caps are empty (no cap): a real agent can need many calls. Seeds set low ones.
GUARDRAILS: Json = {
    "redactPii": True,
    "maxToolCallsPerTurn": None,
    "maxModelCallsPerTurn": 50,
    "maxModelCallsPerConversation": None,
    "maxCostPerConversation": None,
    "whenUnsure": "handoff",
    "blockedTopics": [],
}
# A version saved before the model-call cap was a setting ran on the kernel's 8.
LEGACY_MODEL_CALLS = 8
# Model calls per turn when the builder leaves the field empty: never unlimited, since a looping agent would spend real
# calls until the deadline. Unlimited is a large number typed on purpose.
PLATFORM_MODEL_CALLS = 50
# A chat conversation's budget when the builder leaves the fields empty: never unlimited, so a conversation that
# loops on a real model pauses and asks a person to continue. Cost is in the price table's currency.
PLATFORM_CONVERSATION_CALLS = 200
PLATFORM_CONVERSATION_COST = 5.0
# What the runtime acts on, so the agent page offers only these. Chat is the one channel an agent talks
# on; of the guardrail settings the tool-call and model-call caps reach a turn (definition_of), topics are blocked
# through pinned guardrails; eval-runs score a dataset on the newest version.
CONTROLS: Json = {
    "channels": ["chat"],
    "guardrails": [
        # Masks personal data in what a turn shows and returns.
        "redactPii",
        "maxToolCallsPerTurn",
        "maxModelCallsPerTurn",
        "maxModelCallsPerConversation",
        "maxCostPerConversation",
    ],
    "evals": True,
}


def spec_from_seed(a: AgentDefinition, model: str) -> Json:
    """A seeded agent's spec. Its instruction fragments are kept, so publishing it unchanged serves the same prompt."""
    return {
        "name": a.name,
        "role": a.role,
        # A seed that names its own alias runs on it; the others on the runtime's.
        "model": a.model_alias or model,
        "channels": ["chat"],
        "instructions": "\n\n".join(f.text for f in a.instructions),
        "fragments": [f.model_dump() for f in a.instructions],
        "toolIds": list(a.tools),
        "collections": list(a.default_kb_ids),
        "allTeamKnowledgeBases": a.all_team_knowledge,
        "suggestions": list(a.suggestions),
        # Seeds keep low caps (the seed's tool calls, the kernel's 8 model calls); a real agent sets its own.
        "guardrails": {
            **GUARDRAILS,
            "maxToolCallsPerTurn": a.max_tool_calls,
            "maxModelCallsPerTurn": a.max_model_calls,
        },
    }


CapKey = Literal["maxToolCallsPerTurn", "maxModelCallsPerTurn", "maxModelCallsPerConversation"]


def _cap(spec: AgentSpec, key: CapKey, legacy: int | None) -> int | None:
    """A per-turn cap from the version: a number, or None for no cap; `legacy` when the version predates the key."""
    caps = spec.get("guardrails") or {}
    if key not in caps:
        return legacy
    if not isinstance(cast(object, caps), dict):
        # A version whose `guardrails` is not an object fails as indexing it always has.
        raise TypeError(f"guardrails is not an object: {caps!r}")
    value = caps.get(key)
    return None if value is None else int(value)


def memory_of(spec: Json) -> AgentMemory:
    """The agent's memory setting: on with every kind unless the spec says otherwise."""
    held = cast(AgentSpec, spec).get("memory") or {}
    return cast(AgentMemory, {"enabled": True, "kinds": ["fact", "preference", "episode"], **held})


class ToolUse(TypedDict):
    """How the agent uses its tools (the spec's `tools`): tools offered on every turn, its own per-turn cap on
    search_tools, present and load_skill (None takes the install's), and whether it may search its knowledge (None is
    on when it has bases)."""

    pinned: list[str]
    discoveryCap: int | None
    knowledgeSearch: bool | None


def tool_use_of(spec: Json) -> ToolUse:
    """The stored `tools` settings, each unset value as None; a version saved before them has none. A pin whose
    grant is gone (dropped as stale by a grant route) is left out: it offers nothing."""
    held = json_object(spec.get("tools"))
    cap, search = held.get("discoveryCap"), held.get("knowledgeSearch")
    return {
        "pinned": pins_following_grants(json_list(held.get("pinned")), json_list(spec.get("toolIds"))),
        "discoveryCap": cap if isinstance(cap, int) and not isinstance(cap, bool) else None,
        "knowledgeSearch": search if isinstance(search, bool) else None,
    }


def definition_of(agent_id: str, version: int, spec: Json) -> AgentDefinition:
    """The catalogue definition the runtime serves for one version."""
    s = cast(AgentSpec, spec)
    text = s.get("instructions") or ""
    raw = s.get("fragments") or []
    fragments = [Fragment.model_validate(f) for f in raw]
    if not fragments or "\n\n".join(f.text for f in fragments) != text:
        fragments = [Fragment(text=text or f"You are {s['name']}. {s['role']}")]
    never: list[str] = []
    if agent_brief.mode_of(spec) is not None:
        # Written from a brief or beside one: the model reads each mention as the name it knows the target under.
        fragments = [Fragment(text=agent_brief.rendered(f.text, spec), stable=f.stable) for f in fragments]
        never = [agent_brief.rendered(rule, spec) for rule in agent_brief.never_of(spec)]
    patterns = agent_brief.patterns_of(spec)
    widget_settings = s.get("widgets") or {}
    caps = s.get("guardrails") or {}
    document = json_object(json_object(spec.get(DOCUMENT_KEY)).get("written"))
    use = tool_use_of(spec)
    granted = list(s.get("toolIds") or [])
    knowledge_off = use["knowledgeSearch"] is False
    return AgentDefinition(
        id=agent_id,
        name=s["name"],
        role=s["role"],
        version=version,
        instructions=fragments,
        tools=granted,
        pinned_tools=use["pinned"],
        max_builtin_calls=use["discoveryCap"],
        knowledge_search=use["knowledgeSearch"],
        # Knowledge search off is no knowledge at all: chat, test, engine and workflow turns all read the bases from
        # here, so none of them searches a base or cites one. The stored collections are kept for the page.
        default_kb_ids=[] if knowledge_off else list(s.get("collections") or []),
        all_team_knowledge=not knowledge_off and bool(s.get("allTeamKnowledgeBases")),
        accounts={str(k): str(v) for k, v in dict(s.get("accounts") or {}).items()},
        suggestions=list(s.get("suggestions") or []),
        max_tool_calls=_cap(s, "maxToolCallsPerTurn", None),
        max_model_calls=_cap(s, "maxModelCallsPerTurn", LEGACY_MODEL_CALLS) or PLATFORM_MODEL_CALLS,
        max_conversation_calls=_cap(s, "maxModelCallsPerConversation", None) or PLATFORM_CONVERSATION_CALLS,
        max_conversation_cost=float(caps.get("maxCostPerConversation") or PLATFORM_CONVERSATION_COST),
        redact_pii=bool(caps.get("redactPii", True)),
        guardrails=[GuardrailRule.model_validate(p) for p in s.get("guardrailPins") or []],
        skills=[SkillPinRule.model_validate(p) for p in s.get("skillPins") or []],
        model_alias=s.get("model") or None,
        # Off also leaves a chat nothing to pick or override into: a thread's bases must be among these.
        limits=limits_of(spec).model_copy(update={"allowed_knowledge_base_ids": []})
        if knowledge_off
        else limits_of(spec),
        widgets=[WidgetPinRule.model_validate(p) for p in s.get("widgetPins") or []],
        compose=bool(widget_settings.get("compose", False)),
        widgets_per_turn=widget_settings.get("perTurn"),
        memory_enabled=bool(memory_of(spec)["enabled"]),
        memory_kinds=tuple(memory_of(spec)["kinds"]),
        skill_menu=s.get("skillMenu") or "team",
        never=never,
        never_heading=agent_brief.never_heading_of(spec),
        thinking=None if patterns.thinking == "default" else patterns.thinking,
        parallel_reads=patterns.parallel_reads,
        model_settings=model_settings_of(spec),
        loop=SpecLoop.model_validate(json_object(document.get("loop"))),
        sandbox=document.get("sandbox") is not None,
        handoffs=[
            str(json_object(h).get("id"))
            for h in json_list(document.get("agents"))
            if json_object(h).get("use") == "handoff"
        ],
    )


def model_settings_of(spec: Json) -> dict[str, float | int | str]:
    """The version's saved model settings; a value that is not a number or a name is not sent."""
    held = cast(AgentSpec, spec).get("modelSettings") or {}
    return {str(k): v for k, v in held.items() if isinstance(v, int | float | str) and not isinstance(v, bool)}


def agent_review_body(
    agent_id: str, spec: Json, row: AgentRow, v: AgentVersionRow, *, live: Json | None, note: str, by: str
) -> Json:
    """The body of an `agent_publish` review for version `v`; `live` is the spec of the published version, None
    when there is none. The changes are listed against `live`: the version before `v` may be a rejected draft."""
    s = cast(AgentSpec, spec)
    return {
        "agentId": agent_id,
        "agentName": s["name"],
        "version": v.version,
        "fromVersion": row.published_version,
        "note": note,
        "requestedBy": by,
        "savedBy": v.saved_by,
        "tier": "low",
        "tierReason": "No live workflow pins it",
        "approvalsNeeded": 1,
        "candidate": None,
        "published": None,
        "failing": 0,
        "blockers": [],
        "changes": cast(JsonList, change_list(None if live is None else changes_between(live, spec))),
        # The reviewer approves what callers may change along with the agent itself.
        "limits": wire_limits(limits_of(spec)),
        # And sees each pinned guardrail with its switch: one off is not checked once this version is live.
        "guardrailPins": [
            {
                "guardrailId": p["guardrailId"],
                "version": p["version"],
                "name": p["name"],
                "enabled": p.get("enabled", True),
            }
            for p in s.get("guardrailPins") or []
        ],
    }


SEED_BY = "seed"
# On the review request of a change the platform makes itself (a seed update, an app turned on): its approval is not
# held to the team's owner policy (owner_gate). Written here only, never taken from a request, and in no reply.
PLATFORM_CHANGE = "platformChange"


# What stored settings of the wrong shape raise when they are read.
UNREADABLE = (AttributeError, KeyError, TypeError, ValueError)


async def _seeds_read(rt: Runtime, agent_id: str, version: int) -> AgentVersionRow | None:
    """A version as a seed's change reads it; None, logged, when its stored settings are not an object, so the change is
    skipped and the service starts."""
    try:
        return await registry(rt).version(agent_id, version)
    except UNREADABLE as e:
        # The kind of error only: its text can quote the agent's settings.
        log.warning("seed_agent_change_skipped", agent=agent_id, version=version, error=type(e).__name__)
        return None


async def seed_agent_version(
    rt: Runtime,
    agent_id: str,
    change: Callable[[Json], Awaitable[Json]],
    note: str,
    *,
    by: str = SEED_BY,
) -> None:
    """A seed's change to an agent (a pinned guardrail or skill) as a new version from the published spec: published
    at once in dev, through an `agent_publish` review elsewhere. A draft a person saved, before this or beside it, is
    never stepped over: the seed waits for the next start, and the person can pin it themselves. An agent that cannot
    be read is logged and left as it is, so it does not stop the service's start. `by` is who the change is recorded
    as made by: the seed, or the platform for a team's Ops Assistant."""
    reg = registry(rt)
    row = await reg.row(agent_id)
    if row.published_version is None:
        return
    newest = await _seeds_read(rt, agent_id, row.version)
    published = await _seeds_read(rt, agent_id, row.published_version)
    if newest is None or published is None:
        return
    if row.version != row.published_version and newest.saved_by != by:
        log.info("seed_agent_change_deferred", agent=agent_id, note=note, draft_saved_by=newest.saved_by)
        return
    if any(r.status == "pending" for r in await reg.requests("agent", agent_id)):
        log.info("seed_agent_change_deferred", agent=agent_id, note=note, reason="review open")
        return
    live = dict(published.spec)
    try:  # before the save, which would leave a draft nobody can publish
        spec = await change(dict(live))
        definition_of(agent_id, row.version, spec)
    except UNREADABLE as e:
        # The kind of error only: its text can quote the agent's settings.
        log.warning("seed_agent_change_skipped", agent=agent_id, version=row.published_version, error=type(e).__name__)
        return
    base = (row.version, digest_of(newest.spec))
    try:
        await save_platform_change(rt, row, live, spec, base, team_id=row.team_id, by=by, note=note, review_id="seed")
    except Conflict as e:
        if e.code != "stale_base":
            raise
        log.info("seed_agent_change_deferred", agent=agent_id, note=note, reason="draft saved meanwhile")


async def save_platform_change(
    rt: Runtime,
    row: AgentRow,
    live: Json,
    spec: Json,
    base: tuple[int, str],
    *,
    team_id: str,
    by: str,
    note: str,
    review_id: str,
) -> bool:
    """Saves `spec`, a change the platform makes to the published spec `live` (a seed update, an app turned on), and
    publishes it, or opens its review when the policy of `team_id` asks for one, as for a person's publish. The save
    goes with what follows it: one that fails leaves no draft, which would hold back the next change. `base` is the
    version and digest of the newest version when the change was made. True when it was published.

    Raises:
        Conflict: `stale_base` when a draft was saved after `base` was read; the draft is kept and nothing changes.
    """
    from .publish_policy import decide  # noqa: PLC0415 - publish_policy imports this module's callers' layer

    reg = registry(rt)
    decision = await decide(rt, area="agents", team_id=team_id, old=live, new=spec)
    if not decision.review_required:
        async with publish_and_serve(rt, row.id, spec):
            n = await reg.save(row.id, spec, by=by, note=note, base=base)
            await reg.publish(row.id, n, by=by, review_id=review_id)
        return True
    async with reg.held(row.id):
        n = await reg.save(row.id, spec, by=by, note=note, base=base)
        v = await reg.version(row.id, n)
        body = {
            **agent_review_body(row.id, spec, row, v, live=live, note=note, by=by),
            **decision.record(),
            PLATFORM_CHANGE: True,
        }
        await reg.open_request("agent", row.id, n, note=note, by=by, body=body, approved=False)
    return False


def require_owner_or_admin(me: Principal, *, area: str, team_id: str, created_by: str, what: str) -> None:
    """Deleting a shared rule or procedure (`skills` or `guardrails` delete): an admin of the team that owns it, or
    whoever created it, whatever their role now (`own` in every member role's grid)."""
    can(caller_of(me), area, "delete", team=team_id, owner=created_by, what=what)


def registry(rt: Runtime) -> AgentRegistry:
    return AgentRegistry(rt.db)


@dataclass(frozen=True)
class ServedAgent:
    """A version built and ready to serve: its catalogue definition and the agent's own graph, None without a graph
    builder."""

    definition: AgentDefinition
    graph: Any


def build_agent(rt: Runtime, agent_id: str, version: int, spec: Json) -> ServedAgent:
    """The part of going live that can fail, apart from `serve`, so an approval runs it before it writes."""
    graph = rt.agent_graph(agent_id) if rt.agent_graph is not None else None
    return ServedAgent(definition_of(agent_id, version, spec), graph)


async def published_settings(rt: Runtime, agent_id: str, version: int) -> Json:
    """The settings of an agent's published version, once they can be read as serving them would.

    Raises:
        Conflict: `agent_unreadable` when they cannot be, whatever is wrong with them.
    """
    try:
        spec = (await registry(rt).version(agent_id, version)).spec
        definition_of(agent_id, version, spec)
    except UNREADABLE as e:
        raise settings_unreadable(agent_id, version, e, which="published", then=", so nothing was changed") from None
    return spec


def settings_unreadable(agent_id: str, version: int, e: Exception, *, which: str, then: str = "") -> Conflict:
    """The 409 `agent_unreadable` for the agent's `which` version, logged with the kind of error only: its text can
    quote the agent's settings."""
    log.warning("agent_settings_unreadable", agent=agent_id, version=version, error=type(e).__name__)
    return Conflict(
        f"The settings of this agent's {which} version ({version}) cannot be read{then}. "
        "Publish a corrected version, or use another agent.",
        code="agent_unreadable",
    )


def serve(rt: Runtime, built: ServedAgent) -> None:
    """Serves the built version: its definition in the catalogue and its graph under `agent:<id>`."""
    rt.catalog.put_agent(built.definition)
    if built.graph is not None:
        rt.graphs[f"agent:{built.definition.id}"] = built.graph


def go_live(rt: Runtime, agent_id: str, version: int, spec: Json) -> None:
    """Builds and serves `version`."""
    serve(rt, build_agent(rt, agent_id, version, spec))


# The version of a build made before its save: a save may rewrite the draft or open the next version.
UNNUMBERED = 0


@asynccontextmanager
async def publish_and_serve(
    rt: Runtime, agent_id: str, spec: Json, checked: AgentVersionRow | None = None
) -> AsyncGenerator[None]:
    """Saves the writes of its block, which publish `spec`, as one transaction, then serves it unless the agent is
    paused. The build, which can fail, comes first, so a publish that fails changes nothing; the version is served only
    once it is committed, so no caller may hold a request transaction of its own. The agent is held for the
    block, which calls no other service; `checked`, the version `spec` was read from, must still be that text."""
    built = build_agent(rt, agent_id, UNNUMBERED, spec)
    async with registry(rt).held(agent_id, checked):
        yield
        # The agent's row is locked: a pause either shows here or waits for this commit.
        row = await registry(rt).row(agent_id)
    if not row.paused:
        serve(rt, replace(built, definition=built.definition.model_copy(update={"version": row.published_version})))


def take_down(rt: Runtime, agent_id: str) -> None:
    """Out of service: no new chat, turn or thread. The agent's graph stays compiled so a turn under way, or one paused
    at an approval, still resumes and finishes (drain, not cut: definitions-and-versions.md)."""
    rt.catalog.drop_agent(agent_id)


async def live_agent(rt: Runtime, agent_id: str) -> AgentDefinition | None:
    """The live agent `agent_id` when the caller's tenant holds it; None when it is not live or the tenant holds none,
    for a route that takes the id from the caller's own records (a thread, the team's default)."""
    if agent_id not in await registry(rt).tenant_owners({agent_id}):
        return None
    return rt.catalog.agent(agent_id)


async def in_flight_agent(rt: Runtime, agent_id: str) -> AgentDefinition | None:
    """`live_agent`, or the definition a turn under way started on after the agent was paused (it may finish)."""
    if agent_id not in await registry(rt).tenant_owners({agent_id}):
        return None
    return rt.catalog.agent_in_flight(agent_id)


async def pinned_definition(rt: Runtime, agent_id: str, version: int) -> AgentDefinition | None:
    """The agent at a published version a deployment pins, from the registry store, kept in the catalogue so the
    chat graph serves it; None when that version was never published or the caller's tenant holds no such agent (the
    catalogue holds every tenant's)."""
    if agent_id not in await registry(rt).tenant_owners({agent_id}):
        return None
    if (known := rt.catalog.agent_at(agent_id, version)) is not None:
        return known
    spec = await registry(rt).published_spec(agent_id, version)
    if spec is None:
        return None
    definition = definition_of(agent_id, version, spec)
    rt.catalog.put_pinned(definition)
    return definition


async def refuse_new_turns(rt: Runtime, agent_id: str) -> None:
    """Raises 409 `agent_paused` when the agent is paused; new conversations, messages and turns wait for a resume."""
    if agent_id not in await registry(rt).tenant_owners({agent_id}):
        return  # another tenant's agent: the caller's route answers NotFound, never its name or state
    if rt.catalog.agent(agent_id) is not None:
        return
    try:
        row = await registry(rt).row(agent_id)
    except NotFound:
        return
    if row.paused:
        name = rt.catalog.agent_in_flight(agent_id)
        label = name.name if name else agent_id
        raise Conflict(
            f"{label} is paused, so it takes no new messages. A reply already under way finishes.",
            code="agent_paused",
        )


# What the seed file decides about a seeded agent; the model, pins and limits are left to the version.
SEED_FIELDS = (
    "name",
    "role",
    "instructions",
    "fragments",
    "toolIds",
    "collections",
    "allTeamKnowledgeBases",
    "suggestions",
)


async def follow_seed(rt: Runtime, a: AgentDefinition, row: AgentRow) -> None:
    """A seeded agent whose published version the seed still owns (saved by the seed) takes the seed file's change as
    a new version, so editing the seed reaches a database seeded before it. Once a person has published a version the
    agent is theirs and the seed leaves it alone."""
    if row.published_version is None:
        return
    published = await _seeds_read(rt, a.id, row.published_version)
    if published is None or published.saved_by != SEED_BY:
        return
    want = {k: v for k, v in spec_from_seed(a, rt.settings.model_alias).items() if k in SEED_FIELDS}
    spec = published.spec
    if all(spec.get(k) == v for k, v in want.items()):
        return

    async def change(s: Json) -> Json:
        return {
            **s,
            **want,
            "guardrails": {
                **cast(Json, s.get("guardrails") or GUARDRAILS),
                "maxToolCallsPerTurn": a.max_tool_calls,
                "maxModelCallsPerTurn": a.max_model_calls,
            },
        }

    await seed_agent_version(rt, a.id, change, "Seed updated")


async def load(rt: Runtime, seed: Catalog) -> None:
    """At start, inside the seed's tenant: seeds a row for each catalogue agent that has none and brings a seeded agent
    the seed still owns up to its seed file (`follow_seed`; one a person has published is left alone). A seed id or
    slug already held outside the seed's tenant is skipped with a warning, and the service starts without it. Serving
    is `serve_published`, for every tenant."""
    reg = registry(rt)
    have = {r.id: r for r in await reg.rows()}
    for a in list(seed.agents):
        if a.id not in have:
            spec = spec_from_seed(a, rt.settings.model_alias)
            if not await reg.create_if_absent(spec, by=SEED_BY, team_id=SEED_TEAM, agent_id=a.id, version=a.version):
                log.warning("seed_agent_held_elsewhere", agent=a.id)
        else:
            await follow_seed(rt, a, have[a.id])


async def serve_published(rt: Runtime) -> None:
    """At start: serves exactly every tenant's published, unpaused versions, so an agent that was paused or deleted
    stays that way across a restart. One read past the tenant finds the pointers, then each tenant's specs are read
    under its own; a failure in one tenant is logged, its agents stay out until `serve_unread` reads them, and the
    others are served. An agent whose published version cannot be built is logged and left out whole, and no other
    version of it takes its place."""
    reg = registry(rt)
    wanted: dict[str, set[tuple[str, int]]] = {}
    for tenant_id, aid, published, paused in await reg.published_pointers():
        if published is not None and not paused:
            wanted.setdefault(tenant_id, set()).add((aid, published))
    served = {aid for keys in wanted.values() for aid, _ in keys}
    for a in list(rt.catalog.agents):
        if a.id not in served:
            take_down(rt, a.id)
    for tenant_id, keys in wanted.items():
        try:
            with isolation.tenant_wide(SERVE_PUBLISHED, tenant_id=tenant_id):
                specs = await reg.published_specs(keys)
        except Exception as e:  # one tenant's failure must not stop the others, nor the service's start
            log.warning("serve_published_failed", tenant=tenant_id, error=type(e).__name__)
            rt.unread_tenants.add(tenant_id)
            for aid, _ in keys:
                rt.catalog.forget_agent(aid)
            continue
        for (aid, n), spec in specs.items():
            _serve_stored(rt, tenant_id, aid, n, spec)


def _serve_stored(rt: Runtime, tenant_id: str, agent_id: str, version: int, spec: JsonValue) -> None:
    """Serves a published version as stored. One that cannot be built is logged and left out, since one agent's failure
    must not stop the others."""
    try:
        go_live(rt, agent_id, version, an_object(spec, "the stored settings"))
    except Exception as e:
        # The kind of error only: its text can quote the agent's settings.
        log.error(
            "published_agent_not_served", agent=agent_id, version=version, tenant=tenant_id, error=type(e).__name__
        )
        rt.catalog.forget_agent(agent_id)


async def serve_unread(rt: Runtime) -> None:
    """Serves the agents of each tenant the start could not read, as they stand now: every agent is read under its lock,
    so a publish, pause or delete beside this keeps the last word. A tenant that fails again waits for the next call."""
    reg = registry(rt)
    for tenant_id in sorted(rt.unread_tenants):
        try:
            with isolation.tenant_wide(SERVE_PUBLISHED, tenant_id=tenant_id):
                for found in await reg.rows():
                    if rt.catalog.agent(found.id) is not None:
                        continue  # published or resumed since the start
                    with suppress(NotFound):  # deleted since the list was read
                        async with reg.held(found.id) as row:
                            if row.paused or row.published_version is None:
                                continue
                            key = (row.id, int(row.published_version))
                            for spec in (await reg.published_specs({key})).values():
                                _serve_stored(rt, tenant_id, *key, spec)
        except Exception as e:  # one tenant's failure must not stop the others, nor the loop that calls this
            log.warning("serve_published_failed", tenant=tenant_id, error=type(e).__name__)
            continue
        rt.unread_tenants.discard(tenant_id)
        log.info("unread_tenant_served", tenant=tenant_id)


def a_day_ago() -> str:
    """The start of an agent's `tasks24h` window, as thread times are written."""
    return (datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def tasks_24h(rt: Runtime) -> dict[str, int]:
    """Threads started in the last day, by agent id: chats (`agent_wrapper` threads naming the agent in their meta) and
    threads on the agent's own graph."""
    since = a_day_ago()
    out: dict[str, int] = {}
    for graph, meta in await GraphStore(rt.db).agent_threads_since(since):
        if meta.get("test") or meta.get(KIND) == TEST:
            continue  # a builder's test, or what one started, is not a task the agent did
        aid = graph.removeprefix("agent:") if graph != "agent_wrapper" else str(meta.get("agentId") or "")
        if aid:
            out[aid] = out.get(aid, 0) + 1
    return out


def rejected_versions(requests: list[PublishRequestRow], versions: list[AgentVersionRow]) -> set[int]:
    """The versions a reviewer turned down, counting only requests made since the copy was last saved. A discard keeps
    the decided requests of the draft it drops, and the next draft takes that number again, so an older request is
    not that draft's. The same cut `publish_requested` makes when a save decides between rewriting and opening the
    next version."""
    saved = {int(v.version): v.saved_at for v in versions}
    return {
        int(r.version)
        for r in requests
        if r.status == "rejected" and int(r.version) in saved and r.created_at >= saved[int(r.version)]
    }


def version_state(row: AgentRow, v: int, pending: PublishRequestRow | None, rejected: set[int]) -> str:
    if v in rejected:
        return "rejected"
    if pending is not None and pending.version == v:
        return "in_review"
    pub = row.published_version
    if v == pub:
        return "published"
    if pub is not None and v < pub:
        return "superseded"
    return "superseded" if v < row.version else "draft"


class WorkflowUse(TypedDict):
    """A workflow that runs an agent: `own` marks the agent's own one-step workflow."""

    workflowId: str
    workflowName: str
    pinnedVersion: int
    status: str
    own: NotRequired[bool]
    # How people reach the agent through this workflow, when its trigger is a message channel: `email` for an
    # email trigger. Absent for a request, schedule or event trigger.
    channel: NotRequired[str]


class GuardrailPinView(TypedDict):
    guardrailId: str
    version: int
    name: str
    topics: list[str]
    enabled: bool


class WidgetPinView(TypedDict):
    widgetId: str
    version: int
    name: str
    requiresTools: list[str]


class AgentView(TypedDict):
    """An agent's reply, in its keys' order. The row's own columns stay as the row holds them; the agents route adds
    the keys marked not required, and fills `usedIn` and `workflowIds`."""

    id: JsonValue
    name: str
    slug: JsonValue
    role: str
    instructions: str
    model: str
    channels: list[str]
    toolIds: list[str]
    collections: list[str]
    allTeamKnowledgeBases: bool
    skillMenu: str
    accounts: dict[str, str]
    teamId: JsonValue
    paused: bool
    availability: str
    version: JsonValue
    publishedVersion: JsonValue
    updatedAt: JsonValue
    tasks24h: int
    autoResolvedRate: int
    workflowIds: list[str]
    guardrails: AgentCaps | Json
    guardrailPins: list[GuardrailPinView]
    wrapperWorkflowId: NotRequired[str]
    limits: Json
    widgetPins: list[WidgetPinView]
    widgets: Json
    memory: AgentMemory
    brief: Json | None
    promptMode: str | None
    patterns: Json
    # tool_use_of's settings; the agents route adds `discoveryCapDefault`, the install's cap, on every reply.
    tools: Json
    modelSettings: dict[str, float | int | str]
    uses: agent_brief.Uses
    controls: Json
    usedIn: list[WorkflowUse]
    staleToolIds: NotRequired[list[str]]
    # On the detail reply only: with `version`, the copy a save names as its base.
    digest: NotRequired[str]
    templateId: NotRequired[JsonValue]
    protection: NotRequired[JsonValue]
    # Who answers for it and its data class (api/agent_governance.py).
    governance: NotRequired[Json]


def agent_view(row: Mapping[str, JsonValue], spec: Json, tasks: int) -> AgentView:
    """An agent's reply; the agents route adds keys of its own (`staleToolIds`, `usedIn`) to it."""
    s = cast(AgentSpec, spec)
    published = row["published_version"]
    availability = "paused" if row["paused"] else "published" if published is not None else "not_published"
    # Built as one literal so the keys keep their order; `wrapperWorkflowId` only once the agent is published.
    return cast(
        AgentView,
        {
            "id": row["id"],
            "name": s["name"],
            "slug": row["slug"],
            "role": s["role"],
            "instructions": s.get("instructions") or "",
            "model": s["model"],
            "channels": s.get("channels") or [],
            "toolIds": s.get("toolIds") or [],
            "collections": s.get("collections") or [],
            "allTeamKnowledgeBases": bool(s.get("allTeamKnowledgeBases")),
            "skillMenu": s.get("skillMenu") or "team",
            "accounts": dict(s.get("accounts") or {}),
            # The owning team comes from the creator's token; the console names it from its teams list.
            "teamId": row["team_id"],
            "paused": bool(row["paused"]),
            "availability": availability,
            "version": row["version"],
            "publishedVersion": published,
            "updatedAt": row["updated_at"],
            "tasks24h": tasks,
            # Needs resolution outcomes per thread, which no table records yet.
            "autoResolvedRate": 0,
            "workflowIds": [],
            "guardrails": s.get("guardrails") or GUARDRAILS,
            "guardrailPins": [
                {
                    "guardrailId": p["guardrailId"],
                    "version": p["version"],
                    "name": p["name"],
                    "topics": p["topics"],
                    "enabled": bool(p.get("enabled", True)),
                }
                for p in s.get("guardrailPins") or []
            ],
            **({"wrapperWorkflowId": f"agent:{row['id']}"} if published is not None else {}),
            "limits": wire_limits(limits_of(spec)),
            "widgetPins": [
                {
                    "widgetId": p["widgetId"],
                    "version": p["version"],
                    "name": p["name"],
                    "requiresTools": required_tools(p.get("tree")),
                }
                for p in s.get("widgetPins") or []
            ],
            "widgets": {"compose": False, "perTurn": None, **(s.get("widgets") or {})},
            "memory": memory_of(spec),
            # Null on a version saved before the brief: the page then starts one from the role and instructions.
            "brief": s.get("brief"),
            "promptMode": agent_brief.mode_of(spec),
            "patterns": agent_brief.patterns_of(spec).model_dump(by_alias=True),
            "tools": cast(Json, tool_use_of(spec)),
            "modelSettings": model_settings_of(spec),
            "uses": agent_brief.uses_of(spec),
            "controls": CONTROLS,
            "usedIn": [],
        },
    )


# Kept on a workflow request for its decision to publish, and left out of the Review the console reads.
STORED_ONLY = frozenset({"definition", "graph", "follows", "workflowName", DELETED_RECORD})


def deleted_record(req: PublishRequestRow) -> Json | None:
    """The name, slug and owner team a request keeps of its deleted record; None while the record exists. Read before
    the record, since another may be saved under the same id."""
    return json_object(req.body.get(DELETED_RECORD)) or None


def _sla_minutes(req: PublishRequestRow, now: datetime, hours: float) -> int | None:
    """Minutes left before the request is overdue, from when it was asked; negative once overdue, and None once
    decided, since a decided review has no deadline left."""
    if req.status not in ("pending", "in_review"):
        return None
    asked = datetime.fromisoformat(str(req.created_at).replace("Z", "+00:00"))
    return int((asked + timedelta(hours=hours) - now).total_seconds() // 60)


class ReviewPolicy(TypedDict):
    id: str
    name: str
    condition: str
    reviewers: str
    sla: str
    onTimeout: str
    fourEyes: bool


class ReviewView(TypedDict):
    """A publish request as the console's Review, in reply order. A kind's view (publish_reviews.view) overrides some
    keys, drops `publish` and adds its own section (`egressHost`, `toolModule`) at the end."""

    id: str
    title: str
    customer: str
    workflowId: str
    workflowName: str
    agentSlug: str
    agentName: str | None
    kind: str
    risk: JsonValue
    confidence: int
    proposal: str
    actionTool: str
    currency: str
    policy: ReviewPolicy
    slaMinutes: int | None
    approvals: list[str]
    decidedBy: NotRequired[str]
    # The withdrawn request this one sends again, whose comments the reviewer reads with it.
    follows: NotRequired[str]
    status: str
    createdAt: str
    decidedAt: NotRequired[str]
    reasoning: JsonValue
    evidence: list[JsonValue]
    agentPublish: NotRequired[Json]
    publish: NotRequired[Json]
    decisionReason: NotRequired[str]
    egressHost: NotRequired[Json]
    toolModule: NotRequired[Json]
    skillPublish: NotRequired[Json]
    # Added by the review list and the routes: who it is assigned to and whether the caller may decide it.
    assignee: NotRequired[JsonValue]
    caseTitle: NotRequired[str | None]
    canDecide: NotRequired[bool]


def review_view(
    req: PublishRequestRow, *, name: str, slug: str, sla_hours: float, now: datetime | None = None
) -> ReviewView:
    """A publish request as the console's Review, kind `agent_publish` or `publish_request`. `sla_hours` is the
    tenant's review deadline (`review_sla.sla_hours`). A decided one says who decided it, when and why."""
    agent = req.kind == "agent"
    body = req.body
    policy: ReviewPolicy = {
        "id": "gp_agent_publish" if agent else "gp_workflow_publish",
        "name": "Agent publish" if agent else "Workflow publish",
        "condition": "every version before it serves",
        "reviewers": "publishers",
        "sla": "1 business day",
        "onTimeout": "Stays pending; the requester is notified",
        "fourEyes": False,
    }
    view = {
        "id": req.id,
        "title": f"Publish {name} v{req.version}",
        "customer": f"Requested by {requester(str(req.requested_by))}",
        "workflowId": "" if agent else req.subject_id,
        "workflowName": name,
        "agentSlug": slug if agent else "",
        "agentName": name if agent else None,
        "kind": "agent_publish" if agent else "publish_request",
        "risk": body.get("tier", "low"),
        "confidence": 1,
        "proposal": req.note,
        "actionTool": "publish_agent" if agent else "publish_workflow",
        "currency": "CAD",
        "policy": policy,
        "slaMinutes": _sla_minutes(req, now or datetime.now(UTC), sla_hours),
        "approvals": [req.decided_by] if req.decided_by else [],
        **({"decidedBy": req.decided_by} if req.decided_by else {}),
        "status": req.status,
        "createdAt": req.created_at,
        **({"decidedAt": req.decided_at} if req.decided_at else {}),
        **({"follows": body["follows"]} if body.get("follows") else {}),
        "reasoning": body.get("changes", []),
        "evidence": [],
        **(
            {"agentPublish": {k: v for k, v in body.items() if k not in ("follows", PLATFORM_CHANGE)}}
            if agent
            else {"publish": {k: v for k, v in body.items() if k not in STORED_ONLY}}
        ),
        **({"decisionReason": req.decision_reason} if req.decision_reason else {}),
    }
    return cast(ReviewView, view)


def require_newest_draft(row: AgentRow, version: int) -> None:
    if version != row.version:
        raise Unprocessable(f"v{version} is not the newest draft (v{row.version}).", code="not_newest_draft")
    if row.published_version == version:
        raise Unprocessable(f"v{version} is already published.", code="already_published")
