"""The agent registry's tables and queries: agents, their immutable versions, and publish requests shared with
workflows. `api/agent_registry.py` decides what is live and builds the console's views."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Annotated, ClassVar, Final, Literal

import sqlalchemy as sa
from pydantic import BaseModel, BeforeValidator, Field, JsonValue, TypeAdapter
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_contracts.agent_settings import DOCUMENT_KEY, settings_of
from ops_service_kit import narrow
from ops_service_kit.errors import Conflict, NotFound
from ops_service_kit.http import Json, JsonList, Out
from ops_service_kit.ids import canonical_json, new_id, now_iso
from ops_service_kit.listing import ListParams
from ops_service_kit.names import SLUG_SUFFIX
from ops_service_kit.names import slugify as kit_slugify
from ops_store import Guarantee, isolation
from ops_store.audit import record as record_audit
from ops_store.dialect import json_text, locked
from ops_store.listing import LISTED, ListPage, list_page
from ops_store.rows import one
from ops_store.rows import rows as read_rows
from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, team_owned_via
from ops_store.search import contains
from ops_store.team_scope import any_team, team_visible

from .base import metadata
from .evals import eval_runs
from .graphs import KIND, graph_threads, mine
from .outbox import agents_outbox
from .publish_log import AUTO_APPROVED_BY, Step, move_live, record_live, record_step
from .tenancy import HELPER_VIEWS, OWNER, SERVE_PUBLISHED, UNIQUE_KEY, current_tenant
from .versioned import VersionedRegistry, change_list, changed_fields, refuse_stale

registry_agents = sa.Table(
    "registry_agents",
    metadata,
    # The tenant the row belongs to, the caller's on insert, with no default (agents 0109).
    sa.Column("tenant_id", sa.String(64), nullable=False, default=current_tenant),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("slug", sa.String(120), nullable=False),
    sa.Column("team_id", sa.String(64), nullable=False, info=LISTED),
    # Newest saved version, draft or published.
    sa.Column("version", sa.Integer, nullable=False, info=LISTED),
    # The version the runtime serves; null until the first publish.
    sa.Column("published_version", sa.Integer),
    sa.Column("paused", sa.Boolean, nullable=False, default=False),
    sa.Column("created_at", sa.String(32), nullable=False),
    sa.Column("updated_at", sa.String(32), nullable=False, info=LISTED),
    # The template the provisioning service made it from, and how the platform protects it: `system` cannot be
    # changed by a person, `managed` can, and the template's fields come back on the next provisioning run.
    sa.Column("template_id", sa.String(120), index=True, info=LISTED),
    sa.Column("protection", sa.String(16)),
    # Who answers for the agent, and the class of data a builder declared for it; null is not set. They are the
    # agent's, not a version's, so changing one saves no version.
    sa.Column("owner_email", sa.String(200)),
    sa.Column("sponsor_email", sa.String(200)),
    sa.Column("declared_data_class", sa.String(16)),
    # A slug is unique within its tenant only.
    sa.UniqueConstraint("tenant_id", "slug", name="uq_registry_agents_tenant_slug"),
    # The agents list, one team's page by update time or version.
    sa.Index("ix_registry_agents_team_updated", "tenant_id", "team_id", "updated_at"),
    sa.Index("ix_registry_agents_team_version", "tenant_id", "team_id", "version"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

registry_agent_versions = sa.Table(
    "registry_agent_versions",
    metadata,
    # The tenant the row belongs to, the caller's on insert, with no default (agents 0109).
    sa.Column("tenant_id", sa.String(64), nullable=False, default=current_tenant),
    sa.Column("agent_id", sa.String(64), sa.ForeignKey("registry_agents.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("version", sa.Integer, primary_key=True),
    sa.Column("spec", sa.JSON, nullable=False),
    sa.Column("digest", sa.String(64), nullable=False),
    sa.Column("note", sa.Text, nullable=False, default=""),
    sa.Column("changes", sa.JSON, nullable=False),
    sa.Column("saved_at", sa.String(32), nullable=False),
    sa.Column("saved_by", sa.String(200), nullable=False),
    sa.Column("published_at", sa.String(32)),
    sa.Column("published_by", sa.String(200)),
    sa.Column("review_id", sa.String(64)),
    info={**TENANT_SCOPED, **team_owned_via("registry_agents", "agent_id")},
)

# The skills each agent's newest version pins (`spec.skillPins`), one row per agent and skill, written in the
# transaction that saves the version (agents 0113), so the skills list counts an agent's pins in SQL. Rows go with
# their agent (the delete and the foreign key); a skill's delete leaves them, as it leaves the specs that pin it.
agent_skill_pins = sa.Table(
    "agent_skill_pins",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False, default=current_tenant),
    sa.Column("agent_id", sa.String(64), sa.ForeignKey("registry_agents.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("skill_id", sa.String(64), primary_key=True),
    # The skill version the agent pins.
    sa.Column("version", sa.Integer, nullable=False),
    # The agent's team.
    sa.Column("team_id", sa.String(64), nullable=False),
    # The skills list counts one team's pins of each skill.
    sa.Index("ix_agent_skill_pins_team_skill", "tenant_id", "team_id", "skill_id"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

publish_requests = sa.Table(
    "registry_publish_requests",
    metadata,
    # Per tenant (migration 0067): a request id is unique within its tenant, and RLS shows a tenant only
    # its own. The records a request publishes (agents, guardrails, skills, widgets) are not per tenant yet (phase B).
    sa.Column("tenant_id", sa.String(64), primary_key=True, default=current_tenant),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("kind", sa.String(16), nullable=False),  # agent | workflow
    sa.Column("subject_id", sa.String(64), nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("status", sa.String(16), nullable=False),  # pending | approved | rejected | returned | withdrawn
    sa.Column("note", sa.Text, nullable=False),
    sa.Column("requested_by", sa.String(200), nullable=False),
    sa.Column("created_at", sa.String(32), nullable=False),
    sa.Column("decided_at", sa.String(32)),
    sa.Column("decided_by", sa.String(200)),
    sa.Column("decision_reason", sa.Text),
    sa.Column("body", sa.JSON, nullable=False),
    # The team of the record the request publishes (agents 0106), written when that record is deleted; empty
    # while it exists, since the record itself names its team.
    sa.Column("team_id", sa.String(64), nullable=False, server_default=""),
    sa.Index("ix_registry_publish_requests_team", "tenant_id", "team_id"),
    # The primary key leads with tenant_id, so this adds nothing; it stays until a migration drops it.
    sa.Index("ix_registry_publish_requests_tenant_id", "tenant_id"),
    info=TENANT_SCOPED,
)
sa.Index("ix_registry_publish_requests_subject", publish_requests.c.kind, publish_requests.c.subject_id)
# Whether one workflow's request is pending, within the tenant (agents 0112).
sa.Index("ix_registry_publish_requests_tenant_subject", publish_requests.c.tenant_id, publish_requests.c.subject_id)
# What a request keeps of its record once that is deleted (`withdraw_for_delete`): its name, slug and owner team,
# so the request still opens for the team that owned it.
DELETED_RECORD = "deletedRecord"
# A request id's prefix by kind; workflow kinds take WFP.
REQUEST_PREFIXES = {
    "agent": "AGP",
    "guardrail": "GRP",
    "skill": "SKP",
    "widget": "WDP",
    "deployment": "DPR",
    "tool_module": "TMP",
    "tool_access": "TAR",
    "egress_host": "EGH",
}

# The fields a template update merges (api/routers/templates.py). A change list compares every stored field instead.
SPEC_FIELDS = (
    "name",
    "role",
    "model",
    "channels",
    "instructions",
    "toolIds",
    "collections",
    "guardrails",
    "guardrailPins",
    "skillPins",
    "limits",
    "widgetPins",
    "widgets",
    "brief",
    "promptMode",
    "patterns",
    "tools",
    "modelSettings",
)
ALL_TEAM = "allTeamKnowledgeBases"
# A version's settings as its change list words them, in the order it lists them.
CHANGE_LABELS = {
    **{k: k for k in SPEC_FIELDS},
    "toolIds": "tools",
    "collections": "knowledge bases",
    "guardrailPins": "guardrail pins",
    "skillPins": "skill pins",
    "limits": "caller limits",
    "widgetPins": "widgets",
    "widgets": "widget settings",
    "promptMode": "prompt mode",
    "patterns": "thinking and parallel reads",
    "tools": "pinned tools, discovery cap and knowledge search",
    "modelSettings": "model settings",
    "modelFallback": "model fallback",
    "accounts": "accounts",
    "memory": "memory",
    "skillMenu": "skill menu",
    "suggestions": "suggested questions",
    "neverHeading": "never rules heading",
    f"{DOCUMENT_KEY}.loop": "loop",
    f"{DOCUMENT_KEY}.agents": "helper agents",
    f"{DOCUMENT_KEY}.sandbox": "sandbox",
    f"{DOCUMENT_KEY}.hooks": "hooks",
    f"{DOCUMENT_KEY}.output": "output format",
    f"{DOCUMENT_KEY}.evals": "evals",
}


# (agent, version) pairs per statement of published_specs: two parameters each, under SQL Server's 2100.
PAIRS_PER_QUERY = 500
# Ids tenant_owners names in its statement; past this it reads the tenant's agents and keeps those asked for, as SQL
# Server takes at most 2100 parameters a statement and a caller may ask with the whole serving catalogue.
OWNER_IDS_PER_QUERY = 1000
# A JSON boolean as text: 'true' on PostgreSQL and SQL Server, '1' on SQLite.
_TRUE = ("true", "1")


# What `set_governance` changes: each field as the API and the audit log name it, with its column and its words.
type GovernanceField = Literal["owner", "sponsor", "dataClass"]
GOVERNANCE_COLUMNS: Final[dict[GovernanceField, tuple[str, str]]] = {
    "owner": ("owner_email", "owner"),
    "sponsor": ("sponsor_email", "sponsor"),
    "dataClass": ("declared_data_class", "data class"),
}
GOVERNANCE_CHANGED = "agent.governance.changed"


def _an_object(stored: JsonValue) -> JsonValue:
    return stored if isinstance(stored, dict) else {}


# A version's settings in a read of several agents: stored settings that are no object hold nothing, so one such
# agent does not stop what is read of the others.
StoredSpec = Annotated[dict[str, JsonValue], BeforeValidator(_an_object)]


def name_in(spec: JsonValue, slug: str) -> str:
    """The name a version's settings give its agent, or its slug when they cannot be read, so a page that lists
    several agents shows each of them."""
    return str(spec.get("name") or slug) if isinstance(spec, dict) else slug


def _word(word: str) -> sa.ColumnClause[str]:
    """A fixed word written into the statement, not bound: a GROUP BY must name the same expression the select does,
    and two bound copies of one value are two parameters to SQL Server."""
    return sa.literal_column(f"'{word}'", sa.String())


def digest_of(spec: Json) -> str:
    return hashlib.sha256(canonical_json(spec).encode()).hexdigest()


def slugify(name: str) -> str:
    # Cut before `_unique_slug` adds "-n": the column is 120 wide and a name may be 200 long.
    return kit_slugify(name, width=120, reserve=SLUG_SUFFIX, fallback="agent")


def changes_between(old: Json, new: Json) -> list[str]:
    was_set, now_set = settings_of(old), settings_of(new)
    # The widest knowledge grant says which way it went, as its audit entry does.
    had, has = was_set.pop(ALL_TEAM, False), now_set.pop(ALL_TEAM, False)
    out = changed_fields(was_set, now_set, CHANGE_LABELS)
    if bool(had) != bool(has):
        out.append(f"Switched all of the team's knowledge bases {'on' if has else 'off'}")
    # A guardrail switched off or on names itself, so the review says what stopped (or started) being checked.
    # A pin without an id, or a list of something else, raises as indexing it did.
    pins = [narrow.an_object(p, "guardrail pin") for p in narrow.a_list(new.get("guardrailPins") or [], "pins")]
    held = [narrow.an_object(p, "guardrail pin") for p in narrow.a_list(old.get("guardrailPins") or [], "pins")]
    was = {narrow.required(p, "guardrailId", str): p for p in held}
    for p in pins:
        before = was.get(narrow.required(p, "guardrailId", str))
        if before is not None and before.get("enabled", True) != p.get("enabled", True):
            state = "on" if p.get("enabled", True) else "off"
            out.append(f"Switched {p['name']} v{p['version']} {state}")
    return out


def _mine() -> sa.ColumnElement[bool]:
    """The current tenant's requests, named in every query as well as enforced by RLS: a database without RLS
    (SQL Server, for now) still answers only for the tenant."""
    return publish_requests.c.tenant_id == current_tenant()


async def _name_tenant(c: AsyncConnection) -> None:
    if c.dialect.name == "postgresql":
        await c.execute(sa.text("SELECT set_config('app.tenant_id', :t, true)"), {"t": current_tenant()})


class SkillPin(BaseModel):
    """What the pins table reads of a spec's `skillPins` entry."""

    skill_id: str = Field(alias="skillId")
    version: int


_PINS = TypeAdapter(list[SkillPin])


def pins_of(held: JsonValue) -> dict[str, int]:
    """The skill versions a spec's `skillPins` pins, by skill (the first pin of a skill named twice)."""
    out: dict[str, int] = {}
    for p in _PINS.validate_python(held or []):
        out.setdefault(p.skill_id, p.version)
    return out


async def hold_pins(c: AsyncConnection, agent_id: str, team_id: str, held: JsonValue) -> None:
    """The agent's `agent_skill_pins` rows made those of `held` (the `skillPins` of the spec the caller's transaction
    saves as the agent's newest version)."""
    p = agent_skill_pins
    await c.execute(p.delete().where(mine(p), p.c.agent_id == agent_id))
    pins = pins_of(held)
    if pins:
        rows = [{"agent_id": agent_id, "skill_id": s, "version": v, "team_id": team_id} for s, v in pins.items()]
        await c.execute(p.insert(), rows)


async def refuse_in_review(c: AsyncConnection, kind: str, subject_id: str) -> None:
    """Refuses a save to a record with a waiting request, for a kind whose draft is saved over in place: what a
    reviewer reads stays what was sent. Read in the save's transaction, once it holds the record's row.

    Raises:
        Conflict: `review_open`.
    """
    await _name_tenant(c)
    q = sa.select(publish_requests.c.id).where(
        _mine(),
        publish_requests.c.kind == kind,
        publish_requests.c.subject_id == subject_id,
        publish_requests.c.status == "pending",
    )
    if (await c.execute(q)).first() is not None:
        raise Conflict("The newest version is in review; decide the review first.", code="review_open")


async def publish_requested(c: AsyncConnection, kind: str, subject_id: str, version: int, saved_at: str) -> bool:
    """Whether a publish request names this copy of the version, decided or not. A saver that finds one opens the next
    version instead of rewriting the draft a reviewer saw. Only a request made since the copy was last saved counts:
    a decided request kept from a discarded draft still names the same number, and the next draft takes that number
    again, so it is not that draft's request. The request table is read under RLS, so the tenant is named for its
    policy in this transaction (the registry tables are not per tenant yet, phase B)."""
    await _name_tenant(c)
    q = sa.select(publish_requests.c.id).where(
        _mine(),
        publish_requests.c.kind == kind,
        publish_requests.c.subject_id == subject_id,
        publish_requests.c.version == version,
        publish_requests.c.created_at >= saved_at,
    )
    return (await c.execute(q)).first() is not None


class AgentRow(Out):
    """An agent's row: its slug, owning team, newest and served version, the template that made it, and who answers
    for it."""

    tenant_id: str
    id: str
    slug: str
    team_id: str
    version: int
    published_version: int | None
    paused: bool
    created_at: str
    updated_at: str
    template_id: str | None
    protection: str | None
    owner_email: str | None
    sponsor_email: str | None
    declared_data_class: str | None


class AgentVersionRow(Out):
    """One saved version of an agent; `spec` is the agent's stored document."""

    tenant_id: str
    agent_id: str
    version: int
    spec: Json
    digest: str
    note: str
    changes: JsonList
    saved_at: str
    saved_by: str
    published_at: str | None
    published_by: str | None
    review_id: str | None


class PublishRequestRow(Out):
    """A publish request: what it publishes (`kind`, `subject_id`, `version`), where it stands, and the review's body,
    a document each kind's review writes."""

    tenant_id: str
    id: str
    kind: str
    subject_id: str
    version: int
    status: str
    note: str
    requested_by: str
    created_at: str
    decided_at: str | None
    decided_by: str | None
    decision_reason: str | None
    body: Json
    team_id: str


class HelperRow(Out):
    """A helper agent as its asker's helpers list reads it: its team, live version, whether it is paused, and the
    served version's name and role."""

    id: str
    team_id: str
    published_version: int | None
    paused: bool
    name: str
    role: str


class AgentRegistry(VersionedRegistry[AgentRow, AgentVersionRow]):
    # A slug and a version number are unique keys (CAS); a save writes its version row and moves the agent in one
    # transaction, as does a publish (TRANSACTION). Only one publish request per subject may be pending (CAS).
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.CAS, Guarantee.TRANSACTION})
    head = registry_agents
    history = registry_agent_versions
    subject = "agent_id"
    noun = "Agent"
    # Every read names the caller's tenant as well as the row policies do, for SQLite.
    in_tenant = True
    head_row = AgentRow
    version_row = AgentVersionRow

    async def set_template(self, agent_id: str, *, template_id: str | None, protection: str | None) -> None:
        """Sets what the provisioning service owns on the row; a None leaves that column as it is."""
        values = {k: v for k, v in {"template_id": template_id, "protection": protection}.items() if v is not None}
        if values:
            async with self.tx() as c:
                await c.execute(registry_agents.update().where(registry_agents.c.id == agent_id).values(**values))

    async def published_pointers(self) -> list[tuple[str, str, int | None, bool]]:
        """Every tenant's agents as (tenant, id, published version, paused), read past the tenant at start: the system
        role is granted these four columns of the table only (agents 0107), never a spec."""
        a = registry_agents
        q = sa.select(a.c.tenant_id, a.c.id, a.c.published_version, a.c.paused).where(
            any_team(a, "the start-up serves every team's published agents")
        )
        async with self.system_tx(SERVE_PUBLISHED) as c:
            rows = (await c.execute(q)).all()
        return [(str(t), str(i), None if v is None else int(v), bool(p)) for t, i, v, p in rows]

    async def published_specs(self, keys: set[tuple[str, int]]) -> dict[tuple[str, int], JsonValue]:
        """The spec of each (agent, version) of `keys` in the caller's tenant, in queries of at most PAIRS_PER_QUERY
        pairs (SQL Server takes at most 2100 parameters a statement). Each is as stored, unchecked: the caller reads
        them one by one, so one that is not an object fails alone."""
        v = registry_agent_versions
        ordered = sorted(keys)
        out: dict[tuple[str, int], JsonValue] = {}
        async with self.tx() as c:
            for i in range(0, len(ordered), PAIRS_PER_QUERY):
                chunk = ordered[i : i + PAIRS_PER_QUERY]
                pairs = sa.or_(*(sa.and_(v.c.agent_id == agent, v.c.version == n) for agent, n in chunk))
                q = sa.select(v.c.agent_id, v.c.version, v.c.spec).where(
                    v.c.tenant_id == current_tenant(), pairs, team_visible(v)
                )
                for agent, n, spec in (await c.execute(q)).all():
                    out[(str(agent), int(n))] = spec
        return out

    async def owner_team(self, agent_id: str, conn: AsyncConnection | None = None) -> str | None:
        """The team that owns an agent, whoever is acting; None when there is no such agent. Only for deciding a
        refusal by the owning team, never for showing the agent."""
        return (await self.owner_teams(conn, registry_agents, {agent_id}, OWNER)).get(agent_id)

    async def tenant_owners(self, ids: set[str], table: sa.Table = registry_agents) -> dict[str, str]:
        """Of `ids`, the agents (or the records of `table`) the caller's tenant holds, each with its owning team (''
        for none), whoever is acting. The serving catalogue holds every tenant's agents by id, so a route asks this
        before it serves one from it; only for deciding a refusal, never for showing the record."""
        if not ids:
            return {}
        named = table.c.id.in_(sorted(ids)) if len(ids) <= OWNER_IDS_PER_QUERY else sa.true()
        q = sa.select(table.c.id, table.c.team_id).where(
            table.c.tenant_id == current_tenant(), named, any_team(table, OWNER)
        )
        with isolation.tenant_wide(OWNER):
            async with self.tx() as c:
                found = (await c.execute(q)).all()
        return {str(i): str(team or "") for i, team in found if str(i) in ids}

    async def helpers(self, ids: set[str]) -> dict[str, HelperRow]:
        """Of `ids`, each agent of the caller's tenant with its team, live version, whether it is paused, and the name
        and role of the version it serves, in any team and in one query. The caller decides per row what it may show
        (`HELPER_VIEWS`)."""
        if not ids:
            return {}
        a, v = registry_agents, registry_agent_versions
        served = sa.func.coalesce(a.c.published_version, a.c.version)
        q = (
            sa.select(a.c.id, a.c.team_id, a.c.published_version, a.c.paused, v.c.spec)
            .join(v, sa.and_(v.c.agent_id == a.c.id, v.c.version == served, v.c.tenant_id == a.c.tenant_id))
            .where(a.c.tenant_id == current_tenant(), a.c.id.in_(sorted(ids)), any_team(a, HELPER_VIEWS))
        )
        with isolation.tenant_wide(HELPER_VIEWS):
            async with self.tx() as c:
                found = (await c.execute(q)).mappings().all()
        return {
            str(r["id"]): HelperRow(
                id=str(r["id"]),
                team_id=str(r["team_id"] or ""),
                published_version=r["published_version"],
                paused=bool(r["paused"]),
                name=str(r["spec"].get("name") or r["id"]),
                role=str(r["spec"].get("role") or ""),
            )
            for r in found
        }

    async def page(self, params: ListParams, *, since: str) -> ListPage:
        """One page of the acting team's agents, each row with its newest version's spec and `tasks_24h`, the threads
        started on it since `since` (chats naming it and threads on its own graph; a builder's test and what one started
        are left out). Sorted by name, then the key; `search` matches name, role and slug; `availability`, `teamId` and
        `templateId` filter, and the first two are counted."""
        a, v, t = registry_agents, registry_agent_versions, graph_threads
        name, role = json_text(v.c.spec, "name"), json_text(v.c.spec, "role")
        tasks = (
            sa.select(sa.func.count())
            .select_from(t)
            .where(
                mine(t),
                team_visible(t),
                t.c.created_at >= since,
                sa.or_(
                    t.c.graph == sa.literal("agent:") + a.c.id,
                    sa.and_(t.c.graph == "agent_wrapper", json_text(t.c.meta, "agentId") == a.c.id),
                ),
                sa.func.coalesce(json_text(t.c.meta, "test"), "false").not_in(_TRUE),
                sa.func.coalesce(json_text(t.c.meta, KIND), "live") != "test",
            )
            .scalar_subquery()
        )
        availability = sa.case(
            (a.c.paused == sa.true(), _word("paused")),
            (a.c.published_version.is_not(None), _word("published")),
            else_=_word("not_published"),
        )
        q = (
            sa.select(a, v.c.spec, tasks.label("tasks_24h"))
            .join(v, sa.and_(v.c.tenant_id == a.c.tenant_id, v.c.agent_id == a.c.id, v.c.version == a.c.version))
            .where(a.c.tenant_id == current_tenant(), team_visible(a), team_visible(v))
        )
        async with self.tx() as c:
            return await list_page(
                c,
                q,
                params,
                search=[name, role, a.c.slug],
                sortable={
                    "name": name,
                    "updatedAt": a.c.updated_at,
                    "tasks24h": tasks,
                    "version": a.c.version,
                    "teamId": a.c.team_id,
                    "availability": availability,
                },
                default_sort=name.asc(),
                filters={"availability": availability, "teamId": a.c.team_id, "templateId": a.c.template_id},
                facets={"availability": availability, "teamId": a.c.team_id},
            )

    async def version(self, record_id: str, version: int, c: AsyncConnection | None = None) -> AgentVersionRow:
        """A saved version of an agent the acting team owns; NotFound when there is none (the other registries answer
        None)."""
        found = await super().version(record_id, version, c)
        if found is None:
            raise NotFound(f"Agent {record_id} version {version}")
        return found

    async def search_published(
        self,
        team: str | None,
        search: str,
        offset: int,
        limit: int,
        *,
        ids: list[str] | None = None,
        skip: str | None = None,
    ) -> list[tuple[str, str, str]]:
        """(id, name, role) of `team`'s published agents that are not paused, whose published name or slug holds
        every word of `search`, by name, cut in the query; `ids` answers exactly those of them. `skip` leaves one
        agent out (the one being edited). With no `team`, those the acting team sees."""
        a, v = registry_agents, registry_agent_versions
        name = json_text(v.c.spec, "name")
        q = (
            sa.select(a.c.id, name.label("name"), json_text(v.c.spec, "role").label("role"))
            .select_from(a)
            .join(v, sa.and_(v.c.agent_id == a.c.id, v.c.version == a.c.published_version))
            .where(
                a.c.tenant_id == current_tenant(),
                a.c.team_id == team if team else sa.true(),
                a.c.paused == sa.false(),
                a.c.id != skip if skip else sa.true(),
                team_visible(a),
                team_visible(v),
            )
        )
        if ids is not None:
            q = q.where(a.c.id.in_(ids))
        else:
            q = q.where(*(sa.or_(contains(name, w), contains(a.c.slug, w)) for w in search.split()))
        q = q.order_by(name, a.c.id).offset(offset).limit(limit)
        async with self.tx() as c:
            found = (await c.execute(q)).all()
        return [(str(i), str(n or ""), str(r or "")) for i, n, r in found]

    async def named_versions(self, keys: set[tuple[str, int]]) -> dict[tuple[str, int], tuple[str, str]]:
        """Each (agent, version) of `keys` the acting team sees, as that version's name and the agent's slug, in one
        query (a second for versions a discard dropped); a key the team does not see is left out. A list of publish
        requests reads its agents this way."""
        if not keys:
            return {}
        v, a = registry_agent_versions, registry_agents
        pairs = sa.or_(*(sa.and_(v.c.agent_id == agent, v.c.version == n) for agent, n in sorted(keys)))
        q = (
            sa.select(v.c.agent_id, v.c.version, v.c.spec, a.c.slug)
            .join(a, a.c.id == v.c.agent_id)
            .where(pairs, team_visible(a), team_visible(v))
        )
        async with self.tx() as c:
            rows = (await c.execute(q)).mappings().all()
            found = {
                (str(r["agent_id"]), int(r["version"])): (name_in(r["spec"], str(r["slug"])), str(r["slug"]))
                for r in rows
            }
            # A decided request kept from a discarded draft names a version that is gone; the agent's newest version
            # names it, so the request still opens and still lists.
            gone = {agent for agent, n in keys if (agent, n) not in found}
            if gone:
                newest = (
                    sa.select(a.c.id, a.c.slug, v.c.spec)
                    .join(v, sa.and_(v.c.agent_id == a.c.id, v.c.version == a.c.version))
                    .where(a.c.id.in_(sorted(gone)), team_visible(a), team_visible(v))
                )
                for r in (await c.execute(newest)).mappings().all():
                    for agent, n in keys:
                        if agent == r["id"] and (agent, n) not in found:
                            found[(agent, n)] = (name_in(r["spec"], str(r["slug"])), str(r["slug"]))
        return found

    async def published_spec(self, agent_id: str, version: int) -> Json | None:
        """A version's spec when it was published at some point, so a deployment pinned to it keeps serving it after a
        newer version goes live; None for a draft or an unknown version. Chat and widgets read pins here."""
        q = sa.select(registry_agent_versions.c.spec, registry_agent_versions.c.published_at).where(
            registry_agent_versions.c.agent_id == agent_id,
            registry_agent_versions.c.version == version,
            team_visible(registry_agent_versions),
        )
        async with self.tx() as c:
            r = (await c.execute(q)).first()
        return dict(r[0]) if r is not None and r[1] is not None else None

    async def requests(self, kind: str, subject_id: str) -> list[PublishRequestRow]:
        q = (
            sa.select(publish_requests)
            .where(_mine(), publish_requests.c.kind == kind, publish_requests.c.subject_id == subject_id)
            .order_by(publish_requests.c.created_at.desc())
        )
        async with self.tx() as c:
            return await read_rows(c, q, PublishRequestRow)

    async def _unique_slug(self, c: AsyncConnection, name: str) -> str:
        base = slugify(name)
        q = sa.select(registry_agents.c.slug).where(
            mine(registry_agents),
            registry_agents.c.slug.like(f"{base}%"),
            any_team(registry_agents, "a slug is unique across every team"),
        )
        # The team policy shows a team only its own rows; the slug is unique across the tenant's teams.
        async with isolation.tenant_wide_on(c, UNIQUE_KEY) as wide:
            taken = {str(s) for s in (await wide.execute(q)).scalars()}
        n, slug = 2, base
        while slug in taken:
            slug, n = f"{base}-{n}", n + 1
        return slug

    async def create_if_absent(self, spec: Json, *, by: str, team_id: str, agent_id: str, version: int = 1) -> bool:
        """`create` for an agent whose id is fixed (a team's Ops Assistant, a seed agent): False when a row of that id,
        in any tenant, or one racing it for the same slug, is already there, so two first chats at once leave one
        agent and a seed id another tenant holds does not stop the start."""
        try:
            async with self.tx() as c, self.attempt(c):
                await self.create(
                    spec, by=by, team_id=team_id, agent_id=agent_id, version=version, published=True, conn=c
                )
        except IntegrityError:
            return False
        return True

    async def create(
        self,
        spec: Json,
        *,
        by: str,
        team_id: str,
        agent_id: str | None = None,
        version: int = 1,
        published: bool = False,
        template_id: str | None = None,
        protection: str | None = None,
        owner: str | None = None,
        sponsor: str | None = None,
        conn: AsyncConnection | None = None,
    ) -> str:
        if conn is None:
            async with self.tx() as c:
                return await self.create(
                    spec,
                    by=by,
                    team_id=team_id,
                    agent_id=agent_id,
                    version=version,
                    published=published,
                    template_id=template_id,
                    protection=protection,
                    owner=owner,
                    sponsor=sponsor,
                    conn=c,
                )
        c = conn
        aid = agent_id or new_id("ag")
        at = now_iso()
        slug = await self._unique_slug(c, narrow.required(spec, "name", str))
        await c.execute(
            registry_agents.insert().values(
                id=aid,
                slug=slug,
                team_id=team_id,
                version=version,
                published_version=version if published else None,
                paused=False,
                created_at=at,
                updated_at=at,
                template_id=template_id,
                protection=protection,
                owner_email=owner,
                sponsor_email=sponsor,
            )
        )
        await c.execute(
            registry_agent_versions.insert().values(
                agent_id=aid,
                version=version,
                spec=spec,
                digest=digest_of(spec),
                note="Seeded" if published else "",
                changes=change_list(None),
                saved_at=at,
                saved_by=by,
                published_at=at if published else None,
                published_by=by if published else None,
            )
        )
        await hold_pins(c, aid, team_id, spec.get("skillPins"))
        await self._audit_all_team(c, aid, team_id, by=by, before={}, after=spec)
        return aid

    async def _audit_all_team(
        self, c: AsyncConnection, agent_id: str, team_id: str, *, by: str, before: Json, after: Json
    ) -> None:
        """The widest knowledge grant turned on or off leaves an audit entry, on the connection of the save."""
        now = bool(after.get("allTeamKnowledgeBases"))
        if bool(before.get("allTeamKnowledgeBases")) == now:
            return
        name = str(after.get("name") or agent_id)
        await record_audit(
            c,
            agents_outbox,
            tenant_id=current_tenant(),
            team_id=team_id,
            actor=by,
            action="agent.knowledge.all_team",
            target_kind="agent",
            target_id=agent_id,
            summary=f"Gave {name} all of the team's knowledge bases"
            if now
            else f"Took all of the team's knowledge bases from {name}",
            detail={"allTeamKnowledgeBases": now},
        )

    async def save(
        self, agent_id: str, spec: Json, *, by: str, note: str = "", base: tuple[int, str] | None = None
    ) -> int:
        """Saves `spec` as the agent's one draft: it rewrites the newest version while that version is
        unpublished and no publish request has named it; otherwise it opens the next version as the draft, so neither
        what runs nor what a reviewer saw ever changes. The published pointer does not move.

        `base` is the version and digest `spec` was built from. A save that names it is refused when the newest
        version is no longer that one, so a change saved in between is never written over.

        Raises:
            Conflict: `stale_base` when `base` is given and another save landed after it was read.
        """
        at = now_iso()
        v = registry_agent_versions
        async with self.tx() as c:
            # Locked so two saves at once (two tabs, or autosave racing a slow save) take turns: unlocked, both read the
            # same newest version, both open the next one, and the second fails on the version key.
            row = await self.row(agent_id, c, lock=True)
            n = row.version
            newest = await self.newest(c, agent_id, n)
            if base is not None:
                refuse_stale(base, n, digest_of(newest.spec), saved_by=newest.saved_by, saved_at=newest.saved_at)
            asked = await publish_requested(c, "agent", agent_id, n, newest.saved_at)
            if newest.published_at is None and not asked:
                changes = await self.changed_in(c, agent_id, n, lambda v: changes_between(v.spec, spec))
                await c.execute(
                    v.update()
                    .where(v.c.agent_id == agent_id, v.c.version == n)
                    .values(
                        spec=spec,
                        digest=digest_of(spec),
                        note=note or newest.note,
                        changes=changes,
                        saved_at=at,
                        saved_by=by,
                    )
                )
            else:
                n += 1
                await c.execute(
                    v.insert().values(
                        agent_id=agent_id,
                        version=n,
                        spec=spec,
                        digest=digest_of(spec),
                        note=note,
                        changes=await self.changed_in(c, agent_id, n, lambda v: changes_between(v.spec, spec)),
                        saved_at=at,
                        saved_by=by,
                    )
                )
            await c.execute(
                registry_agents.update().where(registry_agents.c.id == agent_id).values(version=n, updated_at=at)
            )
            await hold_pins(c, agent_id, row.team_id, spec.get("skillPins"))
            await self._audit_all_team(c, agent_id, str(row.team_id), by=by, before=newest.spec, after=spec)
        return n

    async def discard_draft(self, agent_id: str, *, by: str) -> int:
        """Drops every version newer than the live one and points the agent back at it; returns the live version. The
        live version and the history up to it are untouched. Decided requests that named a dropped version stay as
        review history; the next draft takes the same number, and `publish_requested` tells its requests from theirs by
        when they were made. The dropped versions' eval runs go, so they do not show against that draft.

        Raises:
            Conflict: `never_published` when nothing is live to go back to, `no_draft` when the live version is the
                newest, `review_open` while a request for a dropped version is pending.
        """
        v = registry_agent_versions
        async with self.tx() as c:
            row = await self.row(agent_id, c, lock=True)
            live = row.published_version
            if live is None:
                raise Conflict(
                    "This agent was never published, so there is no live version to go back to.", code="never_published"
                )
            if row.version <= live:
                raise Conflict("This agent has no draft to discard.", code="no_draft")
            await _name_tenant(c)
            dropped = publish_requests.c.version > live
            scope = (_mine(), publish_requests.c.kind == "agent", publish_requests.c.subject_id == agent_id, dropped)
            open_ = await c.execute(
                sa.select(publish_requests.c.id).where(*scope, publish_requests.c.status == "pending")
            )
            if (pending := open_.scalars().first()) is not None:
                raise Conflict(
                    f"Publish request {pending} is open on the draft. Withdraw it first.", code="review_open"
                )
            await c.execute(
                eval_runs.delete().where(
                    mine(eval_runs),
                    eval_runs.c.kind == "agent",
                    eval_runs.c.asset_id == agent_id,
                    eval_runs.c.version > live,
                )
            )
            dropped_spec = (await self.newest(c, agent_id, row.version)).spec
            await c.execute(v.delete().where(v.c.agent_id == agent_id, v.c.version > live))
            await c.execute(
                registry_agents.update()
                .where(registry_agents.c.id == agent_id)
                .values(version=live, updated_at=now_iso())
            )
            kept = await self.newest(c, agent_id, live)
            await hold_pins(c, agent_id, row.team_id, kept.spec.get("skillPins"))
            # A dropped draft's all-team grant ends with it, so the log says so.
            await self._audit_all_team(c, agent_id, str(row.team_id), by=by, before=dropped_spec, after=kept.spec)
        return live

    async def publish(self, agent_id: str, version: int, *, by: str | None, review_id: str) -> None:
        at = now_iso()
        async with self.tx() as c:
            published = await self.newest(c, agent_id, version)
            await move_live(
                c,
                registry_agents,
                registry_agents.c.id == agent_id,
                kind="agent",
                version=version,
                by=by or "",
                review_id=review_id,
                name=str(published.spec.get("name") or agent_id),
                updated_at=at,
            )
            # After the agent's row, which `move_live` locks: the order a save takes the two in.
            await c.execute(
                registry_agent_versions.update()
                .where(registry_agent_versions.c.agent_id == agent_id, registry_agent_versions.c.version == version)
                .values(published_at=at, published_by=by, review_id=review_id)
            )

    async def set_paused(self, agent_id: str, paused: bool) -> None:
        async with self.tx() as c:
            await c.execute(
                registry_agents.update()
                .where(registry_agents.c.id == agent_id)
                .values(paused=paused, updated_at=now_iso())
            )

    async def set_governance(
        self, agent_id: str, changes: Mapping[GovernanceField, str | None], *, by: str
    ) -> AgentRow:
        """Sets who answers for the agent and its declared data class: a field left out of `changes` stays, None clears
        it. Each field whose value differs leaves one audit entry in the same transaction; when none differs nothing
        is written. No version is saved and `updated_at` stays, as the agent's content did not change.

        Raises:
            NotFound: when the acting team has no such agent.
        """
        async with self.tx() as c:
            # Locked so two changes at once take turns, and each entry's `before` is what the change replaced.
            row = await self.row(agent_id, c, lock=True)
            held = row.model_dump()
            changed: dict[GovernanceField, str | None] = {
                f: new for f, new in changes.items() if held[GOVERNANCE_COLUMNS[f][0]] != new
            }
            if not changed:
                return row
            values = {GOVERNANCE_COLUMNS[f][0]: new for f, new in changed.items()}
            await c.execute(registry_agents.update().where(registry_agents.c.id == agent_id).values(**values))
            for field, new in changed.items():
                column, words = GOVERNANCE_COLUMNS[field]
                await record_audit(
                    c,
                    agents_outbox,
                    tenant_id=current_tenant(),
                    team_id=row.team_id,
                    actor=by,
                    action=GOVERNANCE_CHANGED,
                    target_kind="agent",
                    target_id=agent_id,
                    summary=f"Changed the {words} of agent {row.slug}",
                    detail={"field": field, "before": held[column], "after": new},
                )
            return row.model_copy(update=values)

    async def delete(self, agent_id: str) -> None:
        async with self.tx() as c:
            # The agent's row first, the order every write of an agent takes (`hold`).
            await self.row(agent_id, c, lock=True)
            await c.execute(
                publish_requests.delete().where(
                    _mine(), publish_requests.c.kind == "agent", publish_requests.c.subject_id == agent_id
                )
            )
            await c.execute(
                agent_skill_pins.delete().where(mine(agent_skill_pins), agent_skill_pins.c.agent_id == agent_id)
            )
            await c.execute(registry_agent_versions.delete().where(registry_agent_versions.c.agent_id == agent_id))
            await c.execute(registry_agents.delete().where(registry_agents.c.id == agent_id))

    async def open_request(
        self,
        kind: str,
        subject_id: str,
        version: int,
        *,
        note: str,
        by: str,
        body: Json,
        approved: bool,
        replaces_older: bool = False,
    ) -> PublishRequestRow:
        """Records a publish request; 409 when one is already pending for the subject. With `replaces_older`, a pending
        request for an older version is returned to its author instead: only the newest draft may publish, so
        the older one could only ever put a version live that lacks what was saved since."""
        for attempt in range(3):
            try:
                async with self.tx() as c, self.attempt(c):
                    return await self._open_request(
                        c,
                        kind,
                        subject_id,
                        version,
                        note=note,
                        by=by,
                        body=body,
                        approved=approved,
                        replaces_older=replaces_older,
                    )
            except IntegrityError:
                # Two opens in the tenant took the same number; the next attempt reads the one that landed.
                if attempt == 2:
                    raise
        raise AssertionError("unreachable")

    async def _open_request(
        self,
        c: AsyncConnection,
        kind: str,
        subject_id: str,
        version: int,
        *,
        note: str,
        by: str,
        body: Json,
        approved: bool,
        replaces_older: bool,
    ) -> PublishRequestRow:
        at = now_iso()
        prefix = REQUEST_PREFIXES.get(kind, "WFP")
        pending = (
            await c.execute(
                sa.select(publish_requests.c.id, publish_requests.c.version).where(
                    _mine(),
                    publish_requests.c.kind == kind,
                    publish_requests.c.subject_id == subject_id,
                    publish_requests.c.status == "pending",
                )
            )
        ).first()
        if pending is not None and not (replaces_older and int(pending[1]) < version):
            raise Conflict(f"Publish request {pending[0]} is already open.", code="review_open")
        if pending is not None:
            # Returned, the state a reviewer's send-back leaves, so a late approval of it answers already_decided.
            replaced = f"Replaced by the request for version {version}."
            await self._close(c, pending[0], "returned", by=by, reason=replaced, decided_by=by)
        # The next number after the tenant's highest for this prefix. A row count repeats a number once a request
        # is deleted (an agent's are deleted with it).
        taken = (
            await c.execute(sa.select(publish_requests.c.id).where(_mine(), publish_requests.c.id.like(f"{prefix}-%")))
        ).scalars()
        numbers = [int(i.rsplit("-", 1)[1]) for i in taken if i.rsplit("-", 1)[1].isdigit()]
        row = {
            "id": f"{prefix}-{max(numbers, default=1000) + 1}",
            "kind": kind,
            "subject_id": subject_id,
            "version": version,
            "status": "approved" if approved else "pending",
            "note": note,
            "requested_by": by,
            "created_at": at,
            "decided_at": at if approved else None,
            "decided_by": AUTO_APPROVED_BY if approved else None,
            "decision_reason": None,
            "body": body,
        }
        made = await one(c, publish_requests.insert().values(**row).returning(publish_requests), PublishRequestRow)
        assert made is not None  # an insert that succeeds returns its row
        await record_step(c, "requested", made, by=by, reason=None, team=None)
        return made

    async def record_live(
        self,
        kind: str,
        record_id: str,
        *,
        name: str,
        team: str | None,
        was: int | None,
        now: int,
        by: str,
        review_id: str | None,
    ) -> None:
        """The entry of a version another store made live (`publish_log.record_live`), in the caller's transaction."""
        async with self.tx() as c:
            await record_live(c, kind, record_id, name=name, team=team, was=was, now=now, by=by, review_id=review_id)

    async def _close(
        self,
        c: AsyncConnection,
        request_id: str,
        step: Step,
        *,
        by: str,
        reason: str | None,
        decided_by: str | None,
        team: str | None = None,
        note: str | None = None,
    ) -> bool:
        """Moves a pending request to `step` and records it; False, with nothing written, when another decision got
        there first. `note` is the reason stored where the entry needs none."""
        q = (
            publish_requests.update()
            .where(_mine(), publish_requests.c.id == request_id, publish_requests.c.status == "pending")
            .values(status=step, decided_at=now_iso(), decided_by=decided_by, decision_reason=note or reason)
        )
        if (await c.execute(q)).rowcount != 1:
            return False
        closed = await one(
            c, sa.select(publish_requests).where(_mine(), publish_requests.c.id == request_id), PublishRequestRow
        )
        assert closed is not None  # the row this transaction just wrote
        await record_step(c, step, closed, by=by, reason=reason, team=team)
        return True

    async def all_requests(self) -> list[PublishRequestRow]:
        q = sa.select(publish_requests).where(_mine()).order_by(publish_requests.c.created_at.desc())
        async with self.tx() as c:
            return await read_rows(c, q, PublishRequestRow)

    async def request(self, request_id: str) -> PublishRequestRow:
        q = sa.select(publish_requests).where(_mine(), publish_requests.c.id == request_id)
        async with self.tx() as c:
            r = await one(c, q, PublishRequestRow)
        if r is None:
            raise NotFound(f"Publish request {request_id}")
        return r

    async def set_body(self, request_id: str, body: Json) -> None:
        async with self.tx() as c:
            await c.execute(
                publish_requests.update().where(_mine(), publish_requests.c.id == request_id).values(body=body)
            )

    async def withdraw_request(self, request_id: str, by: str, *, team: str | None = None) -> bool:
        """Marks a pending request withdrawn by its requester, with no decider, so the review lists no approval; False
        when a decision got there first. `team` owns the record, when it is not the acting team."""
        async with self.tx() as c:
            return await self._close(
                c, request_id, "withdrawn", by=by, reason=None, decided_by=None, team=team, note=f"Withdrawn by {by}"
            )

    async def withdraw_for_delete(
        self,
        kind: str,
        subject_id: str,
        *,
        team: str,
        name: str,
        slug: str = "",
        owner_team: str = "",
        by: str,
        digests: Mapping[int, str] | None = None,
    ) -> None:
        """Called first in the transaction that deletes a record: its pending requests are withdrawn, with no decider,
        and every request of it, decided ones too, keeps the record's team, name and slug, so only that team opens it
        after and a record saved later under the same id never lends it another. A versioned record's caller holds
        the record first (`VersionedRegistry.hold`), as an approval does; a workflow's request rows are locked before
        its own, as its approval does. So a delete beside an approval waits instead of deadlocking.
        `digests`: the record's versions, for a kind whose id can be saved again after a delete; a request that kept
        another digest asked for the earlier record, so it is not given this one's team."""
        r = publish_requests
        mine_of = sa.select(r).where(_mine(), r.c.kind == kind, r.c.subject_id == subject_id).order_by(r.c.id)
        record: Json = {"name": name, "slug": slug, "ownerTeam": owner_team}
        async with self.tx() as c:
            for req in await read_rows(c, locked(mine_of, r), PublishRequestRow):
                asked = req.body.get("digest")
                other = digests is not None and asked is not None and digests.get(req.version) != asked
                if req.team_id or other:
                    continue  # an earlier record's, deleted before this one was saved under its id
                values: Json = {"team_id": team, "body": {**req.body, DELETED_RECORD: record}}
                if req.status == "pending":
                    values |= {
                        "status": "withdrawn",
                        "decided_at": now_iso(),
                        "decision_reason": f"Withdrawn when {by} deleted what it asked to publish",
                    }
                await c.execute(r.update().where(_mine(), r.c.id == req.id).values(**values))
                if req.status == "pending":
                    why = "It was deleted."
                    await record_step(c, "withdrawn", req, by=by, reason=why, team=team)

    async def decide_request(self, request_id: str, status: Step, by: str, reason: str | None) -> bool:
        """Records the decision on a pending request; False when another decision got there first."""
        async with self.tx() as c:
            return await self._close(c, request_id, status, by=by, reason=reason, decided_by=by)
