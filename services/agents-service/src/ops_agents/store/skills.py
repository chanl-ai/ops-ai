"""Skills as versioned attachments (spec 11): a procedure written once, published through a review, and
pinned on agents by `{skillId, version}`. Versions are immutable once published; a draft is edited in place until it
is requested. Publish requests are the registry's (`registry_publish_requests`, kind `skill`).

A version's `content`: name, slug, useWhen, loading (`on_match` | `always`), instructions, toolIds, knowledgeBases,
guardrails, inputs (absent when the skill takes none), parts (absent when the skill has none: each part is
{slug, name, useWhen, instructions, inputs, toolIds} read with the shared instructions). `tokens` is what the largest
load adds to a turn: the whole body, or the shared instructions plus the longest part.
"""

from __future__ import annotations

from typing import ClassVar

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_service_kit import narrow
from ops_service_kit.errors import Conflict
from ops_service_kit.http import Json, JsonList, Out
from ops_service_kit.ids import new_id, now_iso
from ops_service_kit.names import slugify
from ops_store import Guarantee
from ops_store.dialect import json_text
from ops_store.listing import LISTED
from ops_store.rows import rows as read_rows
from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, team_owned_via
from ops_store.search import contains
from ops_store.team_scope import any_team, team_visible

from .agent_registry import digest_of, refuse_in_review
from .base import metadata
from .publish_log import move_live
from .tenancy import OWNER, current_tenant
from .versioned import VersionedRegistry, change_list, changed_fields, refuse_stale

registry_skills = sa.Table(
    "registry_skills",
    metadata,
    # The tenant the row belongs to, the caller's on insert, with no default (agents 0109).
    sa.Column("tenant_id", sa.String(64), nullable=False, default=current_tenant),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("slug", sa.String(64), nullable=False),
    sa.Column("owner_team", sa.String(200), nullable=False, info=LISTED),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("origin", sa.String(16), nullable=False, info=LISTED),
    # Newest saved version, draft or published.
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("published_version", sa.Integer),
    # Set once with a reason; terminal. Pins already on agents keep working; new pins are refused.
    sa.Column("deprecated_reason", sa.Text),
    sa.Column("created_at", sa.String(32), nullable=False),
    sa.Column("updated_at", sa.String(32), nullable=False, info=LISTED),
    sa.Column("updated_by", sa.String(200), nullable=False),
    # Who created the skill, written once; delete rights read it (version 1's saved_by changes with each draft save).
    sa.Column("created_by", sa.String(200), nullable=False, server_default=""),
    # The published version's loading (on_match or always), kept on the row so the agent page's picker filters it in
    # the query; null until a first publish.
    sa.Column("published_loading", sa.String(16)),
    # A skill's name is unique within its tenant's team only, so many teams, in any tenant, can hold a copy of the same
    # template (team ids are chosen per tenant).
    sa.UniqueConstraint("tenant_id", "team_id", "slug", name="uq_registry_skills_team_slug"),
    sa.Index("ix_registry_skills_tenant_team", "tenant_id", "team_id"),
    # The skills list filters one team's skills by owner team and by origin (agents 0113).
    sa.Index("ix_registry_skills_team_owner", "tenant_id", "team_id", "owner_team"),
    sa.Index("ix_registry_skills_team_origin", "tenant_id", "team_id", "origin"),
    # The skills list sorts by update time.
    sa.Index("ix_registry_skills_team_updated", "tenant_id", "team_id", "updated_at"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

registry_skill_versions = sa.Table(
    "registry_skill_versions",
    metadata,
    # The tenant the row belongs to, the caller's on insert, with no default (agents 0109).
    sa.Column("tenant_id", sa.String(64), nullable=False, default=current_tenant),
    sa.Column("skill_id", sa.String(64), sa.ForeignKey("registry_skills.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("version", sa.Integer, primary_key=True),
    sa.Column("content", sa.JSON, nullable=False),
    sa.Column("digest", sa.String(64), nullable=False),
    sa.Column("tokens", sa.Integer, nullable=False),
    sa.Column("note", sa.Text, nullable=False, default=""),
    sa.Column("changes", sa.JSON, nullable=False),
    sa.Column("saved_at", sa.String(32), nullable=False),
    sa.Column("saved_by", sa.String(200), nullable=False),
    sa.Column("published_at", sa.String(32)),
    sa.Column("published_by", sa.String(200)),
    sa.Column("review_id", sa.String(64)),
    info={**TENANT_SCOPED, **team_owned_via("registry_skills", "skill_id")},
)


def slug_of(name: str) -> str:
    return slugify(name, width=64, fallback="skill")


LABELS = {
    "name": "name",
    "slug": "slug",
    "useWhen": "use-when line",
    "loading": "loading",
    "instructions": "instructions",
    # The stored content names its tools under `tools` (check_content), so that is the key compared.
    "tools": "tools",
    "knowledgeBases": "knowledge bases",
    "guardrails": "guardrails",
    "refusal": "refusal",
    "inputs": "inputs",
    "parts": "parts",
    "notWhen": "not-when line",
    "steps": "steps",
    "exit": "exits",
    "returns": "results",
    "success": "success checks",
}


def changes_between(old: Json, new: Json) -> list[str]:
    if new.get("source") is not None and new.get("source") != old.get("source"):
        # A skill written as text has its instructions made from it, so one edit is one line.
        old, new = {**old, "instructions": None}, {**new, "instructions": None}
    return changed_fields(old, new, {**LABELS, "source": "skill text"})


def tokens_of(content: Json) -> int:
    """What the body adds to a turn, at four characters a token: the instructions plus the guardrail lines, and with
    parts the longest part on top, since a part is always read with the shared instructions. With steps the longest
    step is added the same way: one step is in the prompt at a time. A count that is billed, so a part that is not an
    object, or a list that is a number, fails the save."""
    lines = narrow.entries(content.get("guardrails"))
    text = str(content.get("instructions") or "") + "".join(str(g) for g in lines)
    parts = [narrow.an_object(p, "part") for p in narrow.entries(content.get("parts"))]
    longest = max((len(str(p.get("instructions") or "")) for p in parts), default=0)
    steps = [narrow.an_object(s, "step") for s in narrow.entries(content.get("steps"))]
    longest += max(
        (len(str(s.get("do") or "")) + len(str(narrow.json_object(s.get("check")).get("text") or "")) for s in steps),
        default=0,
    )
    return max(1, (len(text) + longest + 3) // 4)


class SkillRow(Out):
    """A skill's row: its slug, owning team, newest and newest published version, and why it was deprecated."""

    tenant_id: str
    id: str
    slug: str
    owner_team: str
    team_id: str
    origin: str
    version: int
    published_version: int | None
    deprecated_reason: str | None
    created_at: str
    updated_at: str
    updated_by: str
    created_by: str
    published_loading: str | None


class SkillVersionRow(Out):
    """One saved version of a skill; `content` is the skill's stored document."""

    tenant_id: str
    skill_id: str
    version: int
    content: Json
    digest: str
    tokens: int
    note: str
    changes: JsonList
    saved_at: str
    saved_by: str
    published_at: str | None
    published_by: str | None
    review_id: str | None


class SkillRegistry(VersionedRegistry[SkillRow, SkillVersionRow]):
    # A slug and a version number are unique keys (CAS); a save writes its version and moves the skill in one
    # transaction, as does a publish (TRANSACTION).
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.CAS, Guarantee.TRANSACTION})
    head = registry_skills
    history = registry_skill_versions
    subject = "skill_id"
    noun = "Skill"
    order = ("slug", "id")
    head_row = SkillRow
    version_row = SkillVersionRow

    async def attachable(
        self,
        search: str,
        held: list[str],
        offset: int,
        limit: int,
        *,
        ids: list[str] | None = None,
        loading: str | None = None,
    ) -> list[SkillRow]:
        """Published, live skills an agent does not hold, by slug (the name in URL form, which the search is turned
        into), searched and limited in the query; `ids` returns exactly those."""
        t = registry_skills.c
        if ids is not None:
            q = sa.select(registry_skills).where(t.id.in_(ids), team_visible(registry_skills))
        else:
            q = sa.select(registry_skills).where(
                team_visible(registry_skills),
                t.published_version.is_not(None),
                t.deprecated_reason.is_(None),
                t.id.not_in(held) if held else sa.true(),
                contains(t.slug, slug_of(search) if search.strip() else ""),
                t.published_loading == loading if loading else sa.true(),
            )
        q = q.order_by(t.slug).offset(offset).limit(limit)
        async with self.tx() as c:
            return await read_rows(c, q, SkillRow)

    async def search_team(
        self, team: str, search: str, offset: int, limit: int, *, ids: list[str] | None = None, skip: str | None = None
    ) -> list[tuple[str, str, str]]:
        """(id, name, use-when) of `team`'s published, live skills whose published name or slug holds every word of
        `search`, by name, cut in the query; `ids` answers exactly those of them. `skip` leaves one skill out (the
        one being edited). Another team's skill is never answered, whatever team the caller acts in."""
        t, v = registry_skills.c, registry_skill_versions.c
        name = json_text(v.content, "name")
        q = (
            sa.select(t.id, name.label("name"), json_text(v.content, "useWhen").label("use_when"))
            .select_from(registry_skills)
            .join(registry_skill_versions, sa.and_(t.id == v.skill_id, t.published_version == v.version))
            .where(
                t.team_id == team,
                t.deprecated_reason.is_(None),
                t.id != skip if skip else sa.true(),
                team_visible(registry_skills),
                team_visible(registry_skill_versions),
            )
        )
        if ids is not None:
            q = q.where(t.id.in_(ids))
        else:
            q = q.where(*(sa.or_(contains(name, w), contains(t.slug, w)) for w in search.split()))
        q = q.order_by(name, t.id).offset(offset).limit(limit)
        async with self.tx() as c:
            found = (await c.execute(q)).all()
        return [(str(i), str(n or ""), str(u or "")) for i, n, u in found]

    async def owner_team(self, skill_id: str, conn: AsyncConnection | None = None) -> str | None:
        """The team that owns it, whoever is acting; None when there is none. Only for deciding a refusal by the
        owning team, never for showing the record."""
        return (await self.owner_teams(conn, registry_skills, {skill_id}, OWNER)).get(skill_id)

    async def published_in(self, team: str, ids: list[str] | None = None) -> list[tuple[SkillRow, SkillVersionRow]]:
        """(row, published version) of each published, live skill of `team`, or of those of `ids`: two queries
        whatever the count, for a chat send that offers the team's skills."""
        t, v = registry_skills.c, registry_skill_versions.c
        live = sa.and_(
            t.team_id == team,
            t.published_version.is_not(None),
            t.deprecated_reason.is_(None),
            t.id.in_(ids) if ids is not None else sa.true(),
            team_visible(registry_skills),
        )
        rows_q = sa.select(registry_skills).where(live).order_by(t.slug)
        versions_q = (
            sa.select(registry_skill_versions)
            .join(registry_skills, sa.and_(t.id == v.skill_id, t.published_version == v.version))
            .where(live, team_visible(registry_skill_versions))
        )
        async with self.tx() as c:
            rows = await read_rows(c, rows_q, SkillRow)
            versions = {r.skill_id: r for r in await read_rows(c, versions_q, SkillVersionRow)}
        return [(r, versions[r.id]) for r in rows if r.id in versions]

    async def create(
        self,
        content: Json,
        *,
        owner_team: str,
        team_id: str,
        origin: str,
        by: str,
        skill_id: str | None = None,
        published: bool = False,
    ) -> str:
        sid = skill_id or new_id("sk")
        at = now_iso()
        async with self.tx() as c:
            taken = (
                await c.execute(
                    sa.select(registry_skills.c.id).where(
                        registry_skills.c.slug == content["slug"],
                        registry_skills.c.team_id == team_id,
                        any_team(registry_skills, "a slug is unique within the team that will own the skill"),
                    )
                )
            ).first()
            if taken is not None:
                raise Conflict(
                    f"A skill named {content['name']} exists; give this one another name.", code="name_taken"
                )
            await c.execute(
                registry_skills.insert().values(
                    id=sid,
                    slug=content["slug"],
                    owner_team=owner_team,
                    team_id=team_id,
                    origin=origin,
                    version=1,
                    published_version=1 if published else None,
                    created_at=at,
                    updated_at=at,
                    updated_by=by,
                    created_by=by,
                )
            )
            await c.execute(
                registry_skill_versions.insert().values(
                    skill_id=sid,
                    version=1,
                    content=content,
                    digest=digest_of(content),
                    tokens=tokens_of(content),
                    note="Seeded" if published else "",
                    changes=change_list(None),
                    saved_at=at,
                    saved_by=by,
                    published_at=at if published else None,
                    published_by=by if published else None,
                )
            )
        return sid

    async def save_draft(
        self, skill_id: str, content: Json, *, by: str, note: str, base: tuple[int, str] | None = None
    ) -> int:
        """Edits the newest version while it is an unpublished draft, or opens the next version on top of a published
        one. Published versions never change.

        `base` is the version and stored digest `content` was built from. A save that names it is refused when the
        newest version is no longer that one, so another builder's save to the same draft is never written over.

        Raises:
            Conflict: `stale_base` when `base` is given and another save landed after it was read; `review_open` while
                the newest version waits for a reviewer.
        """
        at = now_iso()
        async with self.tx() as c:
            # Locked so two saves at once take turns: unlocked, both read the same newest version and both pass.
            n = (await self.row(skill_id, c, lock=True)).version
            newest = await self.newest(c, skill_id, n)
            if base is not None:
                refuse_stale(base, n, newest.digest, saved_by=newest.saved_by, saved_at=newest.saved_at)
            await refuse_in_review(c, "skill", skill_id)
            values = {
                "content": content,
                "digest": digest_of(content),
                "tokens": tokens_of(content),
                "note": note,
                "saved_at": at,
                "saved_by": by,
            }
            if newest.published_at is not None:
                n += 1
            changes = await self.changed_in(c, skill_id, n, lambda v: changes_between(v.content, content))
            if newest.published_at is None:
                await c.execute(
                    registry_skill_versions.update()
                    .where(registry_skill_versions.c.skill_id == skill_id, registry_skill_versions.c.version == n)
                    .values(**values, changes=changes)
                )
            else:
                await c.execute(
                    registry_skill_versions.insert().values(
                        skill_id=skill_id,
                        version=n,
                        changes=changes,
                        **values,
                    )
                )
            await c.execute(
                registry_skills.update()
                .where(registry_skills.c.id == skill_id)
                .values(version=n, slug=content["slug"], updated_at=at, updated_by=by)
            )
        return n

    async def publish(self, skill_id: str, version: int, *, by: str, review_id: str) -> None:
        at = now_iso()
        async with self.tx() as c:
            content = (
                await c.execute(
                    sa.select(registry_skill_versions.c.content).where(
                        registry_skill_versions.c.skill_id == skill_id,
                        registry_skill_versions.c.version == version,
                        team_visible(registry_skill_versions),
                    )
                )
            ).scalar_one()
            await move_live(
                c,
                registry_skills,
                registry_skills.c.id == skill_id,
                kind="skill",
                version=version,
                by=by,
                review_id=review_id,
                name=str(dict(content).get("name") or skill_id),
                published_loading=str(dict(content).get("loading") or "on_match"),
                updated_at=at,
                updated_by=by,
            )
            # After the skill's row, which `move_live` locks: the order a save takes the two in.
            await c.execute(
                registry_skill_versions.update()
                .where(registry_skill_versions.c.skill_id == skill_id, registry_skill_versions.c.version == version)
                .values(published_at=at, published_by=by, review_id=review_id)
            )

    async def deprecate(self, skill_id: str, reason: str, *, by: str) -> None:
        async with self.tx() as c:
            await c.execute(
                registry_skills.update()
                .where(registry_skills.c.id == skill_id)
                .values(deprecated_reason=reason, updated_at=now_iso(), updated_by=by)
            )

    async def delete(self, skill_id: str) -> None:
        async with self.tx() as c:
            await self.row(skill_id, c)
            await c.execute(registry_skills.delete().where(registry_skills.c.id == skill_id))
