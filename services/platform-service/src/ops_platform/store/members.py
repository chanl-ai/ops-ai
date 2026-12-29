"""Teams, members and invites.

Role changes and removals lock the team's active admins (`FOR UPDATE`) before deciding, so two requests that each demote
one of two admins cannot both pass the last-admin rule (I6). A removal ends the person's sessions and disables the keys
they created in that team in the same transaction (I10). Each change to an active membership also rewrites the built-in
role assignments that mirror it (`roles.mirror_membership`) in the same transaction. An invite is a `members` row with
status `invited` and a hashed token; reading one by token runs in `system_tx`, because the token is what names the
tenant.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import ClassVar

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_contracts.people import TeamAdminName, TeamPeople, TeamPerson
from ops_service_kit.http import Out
from ops_service_kit.ids import new_id
from ops_service_kit.listing import ListParams
from ops_store import Guarantee
from ops_store.dialect import locked
from ops_store.listing import ListPage, list_page
from ops_store.outbox import add as add_event
from ops_store.rows import one, rows

from .audit import record, record_grants_ending
from .key_events import change_keys
from .lookups import INVITE, lookup
from .roles import admins_in, holds_admin, mirror_membership, team_admins
from .tables import (
    api_keys,
    audit_entries,
    members,
    password_credentials,
    platform_outbox,
    sessions,
    signin_identities,
    signin_providers,
    teams,
    tenants,
    users,
)
from .tenancy import INVITE_LOOKUP, TenantDb
from .workspace import security_team_in

ADMIN = "admin"


def _needs_invite() -> sa.ColumnElement[int]:
    """1 for an active member whose person has no provider link and no password, in a workspace that signs in only
    through a provider (an enabled provider and no enabled password row, the inverse of `signin._password_on`): they
    cannot sign in until a new invite links them. 1/0 rather than a boolean so SQL Server can select it."""
    enabled = sa.select(signin_providers.c.id).where(
        signin_providers.c.tenant_id == members.c.tenant_id, signin_providers.c.enabled == sa.true()
    )
    return sa.case(
        (
            sa.and_(
                members.c.status == "active",
                members.c.user_id.is_not(None),
                ~sa.exists(sa.select(signin_identities.c.id).where(signin_identities.c.user_id == members.c.user_id)),
                ~sa.exists(
                    sa.select(password_credentials.c.user_id).where(password_credentials.c.user_id == members.c.user_id)
                ),
                sa.exists(enabled),
                ~sa.exists(enabled.where(signin_providers.c.kind == "password")),
            ),
            1,
        ),
        else_=0,
    )


# Reported when a member is removed from a team (relay.py): tools-service deletes their own accounts on its apps.
MEMBER_REMOVED = "member.removed"


@dataclass(frozen=True)
class Actor:
    tenant_id: str
    team_id: str
    user_id: str
    request_id: str


@dataclass
class Bulk:
    updated: list[str] = field(default_factory=list[str])
    skipped: list[dict[str, str]] = field(default_factory=list[dict[str, str]])

    def skip(self, member_id: str, reason: str, **more: str) -> None:
        self.skipped.append({"id": member_id, "reason": reason, **more})


@dataclass(frozen=True)
class Invite:
    member_id: str
    tenant_id: str
    team_id: str
    team: str
    email: str
    role: str
    status: str
    invited_at: str
    expires_at: str
    allowed_domains: list[str]
    # The hash of the link it was read by: accepting takes the row only while it still holds this one.
    token_hash: str


def domain_allowed(email: str, allowed: Sequence[str]) -> bool:
    """Whether a workspace takes members at this address: any address while it names no domain."""
    return not allowed or email.rsplit("@", 1)[-1].lower() in {d.lower() for d in allowed}


async def _allowed_domains(c: AsyncConnection, tenant_id: str) -> list[str]:
    q = sa.select(tenants.c.allowed_domains).where(tenants.c.id == tenant_id)
    return (await c.execute(q)).scalar() or []


class PersonName(Out):
    id: str
    email: str
    name: str


class TeamName(Out):
    id: str
    name: str


class TeamOf(Out):
    """A team the person may switch to, with their role there and its active member count."""

    id: str
    name: str
    owner_groups: list[str]
    scope: str
    role: str
    member_count: int


class MemberRow(Out):
    """A team member or invite; `created_at` is when an invite was sent."""

    id: str
    name: str
    email: str
    role: str
    team_id: str
    team: str
    status: str
    created_at: str
    user_id: str | None
    needs_invite: bool = False


class PersonOption(Out):
    """A picker choice: the email (or user id) is the value, the name the label; the hint is the email when it differs
    from the name."""

    id: str
    label: str
    hint: str | None


class _MemberState(Out):
    role: str
    status: str
    user_id: str | None
    email: str


class TeamStore(TenantDb):
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.TRANSACTION, Guarantee.RLS, Guarantee.LOCK})

    async def people_names(self, tenant_id: str, emails: list[str], ids: list[str] | None = None) -> list[PersonName]:
        """The people of the workspace with these emails (any case) or user ids, suspended ones too: a record keeps
        naming who acted, and a service that knew a caller only by id stores the id."""
        wanted = sorted({e.lower() for e in emails})
        q = sa.select(users.c.id, users.c.email, users.c.name).where(
            sa.or_(sa.func.lower(users.c.email).in_(wanted), users.c.id.in_(sorted(set(ids or []))))
        )
        async with self.tenant_tx(tenant_id) as c:
            return await rows(c, q.order_by(users.c.email), PersonName)

    async def team_people(self, tenant_id: str, team_id: str, emails: list[str]) -> TeamPeople:
        """Which of the people with these emails (any case) are active members of the team, and the team's admins
        (`team_admins`, asked for or not), each by name, in one read."""
        wanted = {e.lower() for e in emails}
        name = sa.func.coalesce(users.c.name, members.c.email)
        admin = team_admins(team_id)
        q = (
            sa.select(members.c.email, name.label("name"), members.c.role, sa.case((admin, 1), else_=0).label("admin"))
            .outerjoin(users, users.c.id == members.c.user_id)
            .where(
                members.c.team_id == team_id,
                members.c.status == "active",
                sa.or_(sa.func.lower(members.c.email).in_(sorted(wanted)), admin),
            )
            .order_by(name, members.c.email)
        )
        async with self.tenant_tx(tenant_id) as c:
            found = (await c.execute(q)).all()
        return TeamPeople(
            people=[
                TeamPerson(email=r.email, name=r.name, role=r.role, admin=bool(r.admin))
                for r in found
                if r.email.lower() in wanted
            ],
            admins=[TeamAdminName(email=r.email, name=r.name) for r in found if r.admin],
        )

    async def people_count(self, tenant_id: str) -> int:
        """How many people the workspace has: active members, each counted once however many teams they are in. An
        invited person has not joined yet."""
        q = sa.select(sa.func.count(sa.distinct(sa.func.lower(members.c.email)))).where(members.c.status == "active")
        async with self.tenant_tx(tenant_id) as c:
            return int((await c.execute(q)).scalar_one())

    async def names(self, tenant_id: str, ids: list[str]) -> list[TeamName]:
        """The teams of the workspace with these ids, archived ones too, by name: a record keeps naming its team."""
        q = sa.select(teams.c.id, teams.c.name).where(teams.c.id.in_(sorted(set(ids))))
        async with self.tenant_tx(tenant_id) as c:
            return await rows(c, q.order_by(teams.c.name, teams.c.id), TeamName)

    async def _mirror(self, c: AsyncConnection, actor: Actor, user_id: str, role: str | None, at: str) -> None:
        await mirror_membership(
            c,
            tenant_id=actor.tenant_id,
            team_id=actor.team_id,
            user_id=user_id,
            member_role=role,
            security_team=await security_team_in(c, actor.tenant_id),
            granted_by=actor.user_id,
            at=at,
        )

    async def security_team_of(self, tenant_id: str) -> str | None:
        async with self.tenant_tx(tenant_id) as c:
            return await security_team_in(c, tenant_id)

    async def teams_of(self, tenant_id: str, user_id: str, *, everywhere: bool = False) -> list[TeamOf]:
        """The person's active teams with their role; `everywhere` (a workspace admin) adds every other active
        team of the workspace with the role `admin` they hold there through their workspace role."""
        mine = (
            sa.select(teams.c.id, teams.c.name, teams.c.owner_groups, teams.c.scope, members.c.role)
            .join(members, members.c.team_id == teams.c.id)
            .where(members.c.user_id == user_id, members.c.status == "active", teams.c.status == "active")
            .order_by(members.c.created_at, members.c.id)
        )
        counts = (
            sa.select(members.c.team_id, sa.func.count())
            .where(members.c.status == "active")
            .group_by(members.c.team_id)
        )
        async with self.tenant_tx(tenant_id) as c:
            found = list((await c.execute(mine)).all())
            sizes = {str(r[0]): int(r[1]) for r in (await c.execute(counts)).all()}
            if everywhere:
                member_of = {str(r[0]) for r in found}
                others = sa.select(teams.c.id, teams.c.name, teams.c.owner_groups, teams.c.scope, sa.literal("admin"))
                others = others.where(teams.c.status == "active").order_by(teams.c.created_at, teams.c.id)
                found += [r for r in (await c.execute(others)).all() if str(r[0]) not in member_of]
        return [
            TeamOf(
                id=r[0], name=r[1], owner_groups=list(r[2]), scope=r[3], role=r[4], member_count=sizes.get(str(r[0]), 0)
            )
            for r in found
        ]

    async def teams_page(self, tenant_id: str, user_id: str, params: ListParams, *, everywhere: bool) -> ListPage:
        """`teams_of` on the shared list contract, by name: `search` matches the name and `ids` names exact teams
        (the switcher's current team). A workspace admin (`everywhere`) is offered every active team, as admin where
        they are no member; a member count is one correlated count per row of the page, in the page's statement."""
        mine = sa.and_(members.c.team_id == teams.c.id, members.c.user_id == user_id, members.c.status == "active")
        joined = teams.outerjoin(members, mine) if everywhere else teams.join(members, mine)
        others = members.alias("others")
        size = (
            sa.select(sa.func.count())
            .where(others.c.team_id == teams.c.id, others.c.status == "active")
            .correlate(teams)
            .scalar_subquery()
        )
        q = (
            sa.select(
                teams.c.id,
                teams.c.name,
                teams.c.owner_groups,
                teams.c.scope,
                sa.func.coalesce(members.c.role, "admin").label("role"),
                size.label("member_count"),
            )
            .select_from(joined)
            .where(teams.c.status == "active")
        )
        async with self.tenant_tx(tenant_id) as c:
            page = await list_page(
                c,
                q,
                params,
                search=[teams.c.name],
                sortable={"name": teams.c.name_key},
                default_sort=teams.c.name_key.asc(),
            )
        page["data"] = [TeamOf.model_validate(r).model_dump(by_alias=True) for r in page["data"]]
        return page

    async def scope_of(self, tenant_id: str, team_id: str) -> str | None:
        async with self.tenant_tx(tenant_id) as c:
            return (await c.execute(sa.select(teams.c.scope).where(teams.c.id == team_id))).scalar()

    async def role_in(self, tenant_id: str, team_id: str, user_id: str) -> str | None:
        q = sa.select(members.c.role).where(
            members.c.team_id == team_id, members.c.user_id == user_id, members.c.status == "active"
        )
        async with self.tenant_tx(tenant_id) as c:
            return (await c.execute(q)).scalar()

    async def members(self, tenant_id: str, team_id: str, *, roles: list[str], statuses: list[str]) -> list[MemberRow]:
        q = (
            sa.select(
                members.c.id,
                sa.func.coalesce(users.c.name, members.c.email).label("name"),
                members.c.email,
                members.c.role,
                members.c.team_id,
                teams.c.name.label("team"),
                members.c.status,
                members.c.created_at,
                members.c.user_id,
                _needs_invite().label("needs_invite"),
            )
            .join(teams, teams.c.id == members.c.team_id)
            .outerjoin(users, users.c.id == members.c.user_id)
            .where(members.c.team_id == team_id, members.c.status != "removed")
            .order_by(members.c.created_at, members.c.id)
        )
        if roles:
            q = q.where(members.c.role.in_(roles))
        if statuses:
            q = q.where(members.c.status.in_(statuses))
        async with self.tenant_tx(tenant_id) as c:
            return await rows(c, q, MemberRow)

    async def member_page(self, tenant_id: str, team_id: str, params: ListParams) -> ListPage:
        """The team's people and invites on the shared list contract: searched on name and email, filtered and
        counted by `role` and `status`, oldest first, all in SQL on one transaction."""
        name = sa.func.coalesce(users.c.name, members.c.email)
        q = (
            sa.select(
                members.c.id,
                name.label("name"),
                members.c.email,
                members.c.role,
                members.c.team_id,
                teams.c.name.label("team"),
                members.c.status,
                members.c.created_at,
                members.c.user_id,
                _needs_invite().label("needs_invite"),
            )
            # members first: list_page pages by the first table's key.
            .select_from(
                members.join(teams, teams.c.id == members.c.team_id).outerjoin(users, users.c.id == members.c.user_id)
            )
            .where(members.c.team_id == team_id, members.c.status != "removed")
        )
        by = {"role": members.c.role, "status": members.c.status}
        async with self.tenant_tx(tenant_id) as c:
            return await list_page(
                c,
                q,
                params,
                search=[name, members.c.email],
                # teamId sorts by the team's name as shown, in any case; the key ends the order.
                sortable={"name": name, "teamId": teams.c.name_key, **by},
                default_sort=members.c.created_at.asc(),
                filters=by,
                facets=by,
            )

    async def people_options(
        self,
        tenant_id: str,
        team_id: str,
        *,
        search: str | None,
        ids: list[str],
        offset: int,
        limit: int,
        by_user: bool = False,
    ) -> list[PersonOption]:
        """The team's active people as picker choices, searched and paged here: the value is the email (assignments
        match a person by email), or the user id with `by_user` (a record that names its person by id), and the label
        their name. `ids` resolves stored values to their names."""
        name = sa.func.coalesce(users.c.name, members.c.email)
        value = members.c.user_id if by_user else members.c.email
        q = (
            sa.select(value, name, members.c.email)
            .outerjoin(users, users.c.id == members.c.user_id)
            .where(members.c.team_id == team_id, members.c.status == "active", value.is_not(None))
            .order_by(name, members.c.email)
        )
        if ids:
            q = q.where(value.in_(ids) if by_user else sa.func.lower(value).in_([i.lower() for i in ids]))
        elif search:
            like = f"%{search.strip().lower()}%"
            q = q.where(sa.or_(sa.func.lower(name).like(like), sa.func.lower(members.c.email).like(like)))
        async with self.tenant_tx(tenant_id) as c:
            found = (await c.execute(q.offset(offset).limit(limit))).all()
        return [PersonOption(id=r[0], label=r[1], hint=r[2] if r[1] != r[2] else None) for r in found]

    async def invite(
        self, actor: Actor, *, invites: dict[str, str], role: str, expires_at: str, at: str, renew: bool = False
    ) -> tuple[Bulk, list[dict[str, str]]]:
        """`invites` maps each lower-cased email to its token hash. Returns the bulk result and, per invite made, its
        member id and email, each in the order asked; the caller pairs those with the plain tokens it kept. An active
        member is skipped. A person whose invite is pending or expired is skipped too, or with `renew` gets this one
        in its place: the new role, token and expiry, so the link before it stops working. An address outside the
        workspace's allowed domains is skipped with no member id, since its link could not be accepted."""
        bulk, made = Bulk(), list[dict[str, str]]()
        async with self.tenant_tx(actor.tenant_id) as c:
            status = (await c.execute(sa.select(teams.c.status).where(teams.c.id == actor.team_id))).scalar()
            if status != "active":
                raise TeamArchivedError
            allowed = await _allowed_domains(c, actor.tenant_id)
            await lock_members(c, actor.team_id, sa.func.lower(members.c.email).in_(invites))
            # New people have no row to lock yet, so they are added in one order. When two invites add the same new
            # address at one moment, the unique email lets only the first one through.
            for email, token_hash in sorted(invites.items()):
                # Locked, so a person accepting at this moment is read as the member they become.
                known = sa.select(members.c.id, members.c.status).where(
                    members.c.team_id == actor.team_id, sa.func.lower(members.c.email) == email
                )
                existing = (await c.execute(locked(known, members))).first()
                if existing is not None and existing[1] == "active":
                    bulk.skip(existing[0], "already_member", email=email)
                    continue
                renewed = existing is not None and existing[1] == "invited"
                if existing is not None and renewed and not renew:
                    bulk.skip(existing[0], "already_invited", email=email)
                    continue
                if not domain_allowed(email, allowed):
                    bulk.skip("", "domain_not_allowed", email=email)
                    continue
                values = {
                    "role": role,
                    "status": "invited",
                    "user_id": None,
                    "invite_token_hash": token_hash,
                    "invite_expires_at": expires_at,
                    "updated_at": at,
                }
                if existing is None:
                    member_id = new_id("mem")
                    await c.execute(
                        members.insert().values(
                            id=member_id,
                            tenant_id=actor.tenant_id,
                            team_id=actor.team_id,
                            email=email,
                            created_at=at,
                            **values,
                        )
                    )
                else:
                    member_id = existing[0]
                    await c.execute(members.update().where(members.c.id == member_id).values(created_at=at, **values))
                detail: dict[str, JsonValue] = {"email": email, "role": role}
                await _audit(c, actor, "member.invite", member_id, detail | ({"renewed": True} if renewed else {}))
                made.append({"memberId": member_id, "email": email})
        place = {email: i for i, email in enumerate(invites)}
        made.sort(key=lambda m: place[m["email"]])
        bulk.skipped.sort(key=lambda s: place[s["email"]])
        bulk.updated = [m["memberId"] for m in made]
        return bulk, made

    async def reinvite(
        self, actor: Actor, ids: list[str] | None, *, tokens: Mapping[str, str], expires_at: str, at: str
    ) -> tuple[Bulk, list[dict[str, str]]]:
        """A fresh invite on each active member who cannot sign in (`_needs_invite`), the member staying active: its
        token hash and expiry, which an SSO sign-in from that invite consumes to link their person. `ids` None means
        every such member of the team; `tokens` maps each member id the caller may need to a token hash, from
        `affected` read first. Others are skipped `not_affected`, unknown ids `not_found`, and a person who manages
        access or is on the break-glass list `links_own_session`: a link invite never opens an admin's account. A
        member outside the workspace's allowed domains is skipped `domain_not_allowed`: a sign-in refuses their link."""
        bulk, made = Bulk(), list[dict[str, str]]()
        async with self.tenant_tx(actor.tenant_id) as c:
            q = sa.select(members.c.id, members.c.email, _needs_invite(), members.c.user_id).where(
                members.c.team_id == actor.team_id, members.c.status != "removed"
            )
            await lock_members(c, actor.team_id, members.c.id.in_(ids) if ids is not None else _needs_invite() == 1)
            if ids is not None:
                q = q.where(members.c.id.in_(ids))
            found = {str(r[0]): (str(r[1]), bool(r[2]), str(r[3] or "")) for r in (await c.execute(q)).all()}
            allowed = await _allowed_domains(c, actor.tenant_id)
            for member_id in ids if ids is not None else [i for i, (_, need, _u) in found.items() if need]:
                if member_id not in found:
                    bulk.skip(member_id, "not_found")
                    continue
                email, need, user_id = found[member_id]
                if not need or member_id not in tokens:
                    bulk.skip(member_id, "not_affected")
                    continue
                if await holds_admin(c, actor.tenant_id, user_id):
                    bulk.skip(member_id, "links_own_session")
                    continue
                if not domain_allowed(email, allowed):
                    bulk.skip(member_id, "domain_not_allowed")
                    continue
                await c.execute(
                    members.update()
                    .where(members.c.id == member_id, members.c.status == "active")
                    .values(invite_token_hash=tokens[member_id], invite_expires_at=expires_at, updated_at=at)
                )
                await _audit(c, actor, "member.reinvite", member_id, {"email": email})
                bulk.updated.append(member_id)
                made.append({"memberId": member_id, "email": email})
        return bulk, made

    async def people_of(self, tenant_id: str, team_id: str, ids: Sequence[str]) -> dict[str, str]:
        """The person behind each of the team's active members among `ids`, by member id."""
        q = sa.select(members.c.id, members.c.user_id).where(
            members.c.team_id == team_id, members.c.id.in_(list(ids)), members.c.status == "active"
        )
        async with self.tenant_tx(tenant_id) as c:
            return {str(r[0]): str(r[1]) for r in (await c.execute(q)).all() if r[1]}

    async def admins_among(self, tenant_id: str, user_ids: Sequence[str]) -> set[str]:
        """Which of these people manage access in some team or are on the break-glass list (`holds_admin`)."""
        async with self.tenant_tx(tenant_id) as c:
            return await admins_in(c, tenant_id, user_ids)

    async def affected(self, tenant_id: str, team_id: str) -> list[str]:
        """The ids of the team's members `_needs_invite` names, so the caller makes one token for each."""
        q = sa.select(members.c.id).where(members.c.team_id == team_id, _needs_invite() == 1)
        async with self.tenant_tx(tenant_id) as c:
            return [str(r[0]) for r in (await c.execute(q)).all()]

    async def set_role(self, actor: Actor, ids: list[str], role: str, *, at: str) -> Bulk:
        bulk = Bulk()
        async with self.tenant_tx(actor.tenant_id) as c:
            admins = await _lock_admins(c, actor.team_id, ids)
            for member_id in ids:
                row = await _member(c, actor.team_id, member_id)
                if row is None:
                    bulk.skip(member_id, "not_found")
                    continue
                if member_id in admins and role != ADMIN and len(admins) == 1:
                    bulk.skip(member_id, "last_admin")
                    continue
                await c.execute(members.update().where(members.c.id == member_id).values(role=role, updated_at=at))
                if row.status == "active" and row.user_id is not None:
                    await self._mirror(c, actor, row.user_id, role, at)
                if role == ADMIN and row.status == "active":
                    admins.add(member_id)
                else:
                    admins.discard(member_id)
                await _audit(c, actor, "member.role", member_id, {"from": row.role, "to": role})
                bulk.updated.append(member_id)
        return bulk

    async def remove(self, actor: Actor, ids: list[str], *, at: str) -> Bulk:
        bulk = Bulk()
        async with self.tenant_tx(actor.tenant_id) as c:
            admins = await _lock_admins(c, actor.team_id, ids)
            for member_id in ids:
                row = await _member(c, actor.team_id, member_id)
                if row is None:
                    bulk.skip(member_id, "not_found")
                    continue
                if member_id in admins and len(admins) == 1:
                    bulk.skip(member_id, "last_admin")
                    continue
                user_id = row.user_id
                await end_membership(c, actor, member_id, user_id, at=at)
                admins.discard(member_id)
                if user_id is not None:
                    # I10: their sessions end now, and keys they made for this team stop working. An assistant they
                    # connected is a session too; each one that ends is audited in its own team.
                    await record_grants_ending(
                        c, tenant_id=actor.tenant_id, user_id=str(user_id), actor=actor.user_id, by="admin",
                        request_id=actor.request_id,
                    )  # fmt: skip
                    await c.execute(
                        sessions.update()
                        .where(sessions.c.user_id == user_id, sessions.c.revoked_at.is_(None))
                        .values(revoked_at=at)
                    )
                    await change_keys(
                        c,
                        sa.and_(
                            api_keys.c.team_id == actor.team_id,
                            api_keys.c.created_by == user_id,
                            api_keys.c.disabled_at.is_(None),
                        ),
                        {"disabled_at": at},
                    )
                await _audit(c, actor, "member.remove", member_id, {"email": row.email})
                bulk.updated.append(member_id)
        return bulk

    async def invite_by_hash(self, token_hash: str) -> Invite | None:
        async with self.system_tx(INVITE_LOOKUP) as c:
            found = await lookup(c, INVITE, token_hash)
        if not found:
            return None
        r = found[0]
        return Invite(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8] or "", list(r[9]), token_hash)

    async def account_of(self, invite: Invite) -> str | None:
        """The id of the tenant's person who already has the invited email, if any."""
        q = sa.select(users.c.id).where(sa.func.lower(users.c.email) == invite.email.lower())
        async with self.tenant_tx(invite.tenant_id) as c:
            return (await c.execute(q)).scalar()

    async def inviter(self, invite: Invite) -> str | None:
        """The name of the person who sent the invite, from its audit entry; None when that entry names nobody."""
        q = (
            sa.select(sa.func.coalesce(users.c.name, users.c.email))
            .select_from(audit_entries.join(users, users.c.id == audit_entries.c.actor))
            .where(audit_entries.c.action == "member.invite", audit_entries.c.target_id == invite.member_id)
            .order_by(audit_entries.c.at.desc())
            .limit(1)
        )
        async with self.tenant_tx(invite.tenant_id) as c:
            return (await c.execute(q)).scalar()

    async def accept(self, invite: Invite, *, name: str, caller: str | None, at: str, request_id: str) -> str | None:
        """Makes the invited member active for `caller` (a verified session's user id) or, when the email has no
        account, for a new user made from the invite. Returns the user id, or None when the invite was accepted,
        withdrawn or renewed meanwhile. Raises `NotTheInvitee` when the email has an account that is not the
        caller's. Both checks are conditions inside the one transaction, never a read before it: an account made
        after an earlier check is found here, or refuses the insert through `uq_users_tenant_email`, so the link
        never opens it."""
        try:
            return await self._accept(invite, name=name, caller=caller, at=at, request_id=request_id)
        except _AlreadyDone:
            return None
        except IntegrityError as e:
            # Another accept made this email's account between our read and our insert.
            raise NotTheInvitee(signed_in=caller is not None) from e

    async def _accept(self, invite: Invite, *, name: str, caller: str | None, at: str, request_id: str) -> str:
        async with self.tenant_tx(invite.tenant_id) as c:
            user_id = (
                await c.execute(sa.select(users.c.id).where(sa.func.lower(users.c.email) == invite.email.lower()))
            ).scalar()
            if user_id is not None and user_id != caller:
                raise NotTheInvitee(signed_in=caller is not None)
            if user_id is None:
                user_id = new_id("usr")
                await c.execute(
                    users.insert().values(
                        id=user_id,
                        tenant_id=invite.tenant_id,
                        email=invite.email,
                        name=name,
                        status="active",
                        created_at=at,
                    )
                )
            actor = Actor(invite.tenant_id, invite.team_id, user_id, request_id)
            if not await accept_invite_on(
                c, actor, invite.member_id, invite.role, invite.email, token_hash=invite.token_hash, at=at
            ):
                raise _AlreadyDone  # rolls back the user it may have created
        return user_id


async def accept_invite_on(
    c: AsyncConnection,
    actor: Actor,
    member_id: str,
    role: str,
    email: str,
    *,
    token_hash: str,
    at: str,
    via: str | None = None,
) -> bool:
    """The one place a pending invite becomes a membership: the member row turns active for `actor.user_id` with the
    invite's role, the role is mirrored and the accept audited, on the caller's transaction. `role` is the one the
    caller read; when an admin changed it since, the person gets the one the invite holds now. `token_hash` is the
    hash of the link that was opened, and `via` names the sign-in provider when an SSO sign-in accepted it. False when
    the invite was accepted, withdrawn or renewed meanwhile."""
    pending = sa.and_(
        members.c.id == member_id, members.c.status == "invited", members.c.invite_token_hash == token_hash
    )

    async def joined_as(role: str) -> bool:
        done = await c.execute(
            members.update()
            .where(pending, members.c.role == role)
            # An active row keeps its token hash, so a used link still reads as accepted; a null expiry is what says
            # no invite is pending on it (`reinvite` sets one again).
            .values(status="active", user_id=actor.user_id, invite_expires_at=None, updated_at=at)
        )
        return done.rowcount == 1

    if not await joined_as(role):
        # Locked, so the role read here is the one the write below finds.
        now = (await c.execute(locked(sa.select(members.c.role).where(pending), members))).scalar()
        if now is None or not await joined_as(str(now)):
            return False
        role = str(now)
    await mirror_membership(
        c,
        tenant_id=actor.tenant_id,
        team_id=actor.team_id,
        user_id=actor.user_id,
        member_role=role,
        security_team=await security_team_in(c, actor.tenant_id),
        granted_by=actor.user_id,
        at=at,
    )
    await _audit(c, actor, "member.accept", member_id, {"email": email} | ({"provider": via} if via else {}))
    return True


async def use_link_invite_on(
    c: AsyncConnection, actor: Actor, member_id: str, email: str, *, token_hash: str, at: str, via: str
) -> bool:
    """A link invite (`TeamStore.reinvite`) used once, on the person's own active membership: its expiry is cleared so
    it cannot be used again, and no role or membership changes. `token_hash` is the hash of the link that was opened.
    False when that link is not the one pending for `actor.user_id`."""
    done = await c.execute(
        members.update()
        .where(
            members.c.id == member_id,
            members.c.status == "active",
            members.c.user_id == actor.user_id,
            members.c.invite_token_hash == token_hash,
            members.c.invite_expires_at > at,
        )
        .values(invite_expires_at=None, updated_at=at)
    )
    if done.rowcount != 1:
        return False
    await _audit(c, actor, "member.reinvite_accept", member_id, {"email": email, "provider": via})
    return True


class TeamArchivedError(Exception):
    """The team is archived and takes no new members."""


class NotTheInvitee(Exception):
    """The invited email has an account, and the accept is not signed in as it."""

    def __init__(self, *, signed_in: bool) -> None:
        super().__init__("not the invitee")
        self.signed_in = signed_in


class _AlreadyDone(Exception):
    pass


async def end_membership(c: AsyncConnection, actor: Actor, member_id: str, user_id: str | None, *, at: str) -> None:
    """Ends one membership of `actor.team_id`: marked removed, its role assignments gone, and tools-service told. The
    caller audits it and decides what else ends with it (sessions, keys)."""
    await c.execute(
        members.update()
        .where(members.c.id == member_id)
        .values(status="removed", invite_token_hash=None, updated_at=at)
    )
    if user_id is None:
        return
    await mirror_membership(
        c,
        tenant_id=actor.tenant_id,
        team_id=actor.team_id,
        user_id=user_id,
        member_role=None,
        security_team=await security_team_in(c, actor.tenant_id),
        granted_by=actor.user_id,
        at=at,
    )
    # Their own accounts on the team's apps are tools-service's to delete: reported in this transaction, so the removal
    # and the news of it commit together, and relayed until heard.
    await add_event(
        c,
        platform_outbox,
        tenant_id=actor.tenant_id,
        team_id=actor.team_id,
        name=MEMBER_REMOVED,
        key=f"{member_id}:{at}",
        payload={"personId": user_id},
        actor=actor.user_id,
    )


async def lock_members(c: AsyncConnection, team_id: str, *which: sa.ColumnElement[bool]) -> None:
    """Locks the team's member rows that match any of `which`, one after the other by id. Every change of several of a
    team's members begins here, so two of them that share people wait for each other instead of deadlocking."""
    q = sa.select(members.c.id).where(members.c.team_id == team_id, sa.or_(*which))
    for member_id in sorted(str(i) for i in (await c.execute(q)).scalars()):
        await c.execute(locked(sa.select(members.c.id).where(members.c.id == member_id), members))


async def _lock_admins(c: AsyncConnection, team_id: str, ids: Sequence[str]) -> set[str]:
    """Locks the members `ids` and the team's admins, and answers the admins' member ids (`team_admins`). Every
    demotion locks the admins, so two of them wait for each other and the second sees what the first left."""
    await lock_members(c, team_id, members.c.id.in_(ids), team_admins(team_id))
    q = sa.select(members.c.id).where(team_admins(team_id))
    return {str(i) for i in (await c.execute(q)).scalars()}


async def _member(c: AsyncConnection, team_id: str, member_id: str) -> _MemberState | None:
    """The member to change, their row locked, so one who accepts at this moment is read as the member they become."""
    q = sa.select(members.c.role, members.c.status, members.c.user_id, members.c.email).where(
        members.c.id == member_id, members.c.team_id == team_id, members.c.status != "removed"
    )
    return await one(c, locked(q, members), _MemberState)


async def _audit(
    c: AsyncConnection, actor: Actor, action: str, member_id: str, detail: Mapping[str, JsonValue]
) -> None:
    await record(
        c,
        tenant_id=actor.tenant_id,
        team_id=actor.team_id,
        actor=actor.user_id,
        action=action,
        target_kind="member",
        target_id=member_id,
        request_id=actor.request_id,
        detail=detail,
    )
