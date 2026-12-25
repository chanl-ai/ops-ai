"""`can`: the one answer to "may this caller do this" that every service gives.

A caller is one of four kinds, each read from its verified token by `ops_identity`:

| Caller | What it holds |
|---|---|
| Person | Role ids per team (`Principal.access`, from the token's `access` claim); a token without it maps `roles` |
| API key | `KEY_GRANTS` in its own team only: start a live run, cancel the runs it started, run the team's tools |
| Service | The `area:action` scopes its service token lists; nothing else |
| Dev header caller | Every role rule, in dev only (`ops_identity` refuses dev headers); its own records only |

A person's action is held in the team the record belongs to, which must be the team the request acts in (403
`team_forbidden` naming it otherwise), except the Security team's actions (`SECURITY_TEAM_ACTIONS`), held in the
Security team whatever team the request acts in. Scope `own` passes only for a record whose `owner` is the caller.
`not_by` names people who may never take the action, such as an earlier approver of a two-person decision (403
`own_request`); `requested_by` names who asked for it (or saved or started it), refused the same way unless the
person holds Approvals · decide in the deciding team (Admin only by default; a key never). `not_by` is separation of
duties, not a role rule, so it binds the dev header caller too. A token without the `access` claim
maps `roles` through the membership mapping, which the grid test proved equal.

The grid for a role id comes from `Grids`, cached by (tenant, permission version): the version rises with every role,
assignment or membership change, so a cached grid is never stale for the token that carries its version. Built-in
roles answer from code; a custom role needs a fetcher.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ops_identity import Principal
from ops_service_kit.errors import Forbidden

from .catalogue import (
    ACTIONS,
    ANY_TEAM,
    AREAS,
    BUILTIN_ROLES,
    GROUP_SUFFIX,
    MEMBER_ROLE_TO_BUILTIN,
    SCOPES,
    SECRET_WRITES,
    SECURITY_TEAM_ACTIONS,
    SELF_APPROVAL,
    BuiltinRole,
    Grant,
    Scope,
    base_role,
    builtin_roles_for,
    decode_grid,
)
from .policies import policy

BUILTIN_GRIDS: dict[str, tuple[Grant, ...]] = {r.id: r.grants for r in BUILTIN_ROLES}
BUILTIN_NAMES = {r.id: r.name for r in BUILTIN_ROLES}


def effective_grids(stored: Mapping[str, Iterable[Grant]], role_ids: Iterable[str]) -> dict[str, tuple[Grant, ...]]:
    """The one answer for what each role grants, read by `can()`, platform-service's live check, the group guard and
    the roles page alike: its stored rows; a built-in role with none answers its seed, and any other role nothing. Two
    readers that answered an emptied built-in role differently let a group be given a role the live check still read
    as privileged."""
    return {r: tuple(stored[r]) if r in stored else BUILTIN_GRIDS.get(r, ()) for r in role_ids}


# The role whose `*` (workspace) assignment may decide a review that names any role.
ADMIN_ROLE = "admin"
_CELLS = frozenset((a, x) for a in AREAS for x in ACTIONS)

# An API key is a bank system acting for one team: it starts live runs and cancels the runs it
# started, and runs the team's tools (over MCP a key lists and runs read tools; a write
# always waits for a person). It never decides, edits, test-runs or reads another team's records.
KEY_GRANTS: dict[tuple[str, str], Scope] = {
    ("workflows", "run"): "all",
    ("cases", "manage"): "own",
    ("tools", "run"): "all",
}

FetchGrids = Callable[[str, int, list[str]], Awaitable[Mapping[str, Iterable[Grant]]]]


@dataclass
class Grids:
    """Role id to grants. Built-in roles from code; others from `fetch` (tenant, version, role ids), cached per
    (tenant, version) and dropped when a newer version is seen for the tenant."""

    fetch: FetchGrids | None = None
    _cache: dict[str, tuple[int, dict[str, tuple[Grant, ...]]]] = field(
        default_factory=dict[str, tuple[int, dict[str, tuple[Grant, ...]]]]
    )

    def known(self, tenant_id: str, version: int | None, role_ids: Iterable[str]) -> dict[str, tuple[Grant, ...]]:
        """The grids `can` uses synchronously: what the cache holds for this version, the stored rows, built-in roles
        included; a built-in role not fetched answers its seed grid."""
        cached = self._cache.get(tenant_id)
        extra = cached[1] if cached and cached[0] == version else {}
        return effective_grids(extra, role_ids)

    async def load(self, tenant_id: str, version: int | None, role_ids: Iterable[str]) -> None:
        """Fetches the roles the cache lacks for this version, built-in ones too, since an admin may have edited them;
        a no-op with no fetcher."""
        missing = list(role_ids)
        cached = self._cache.get(tenant_id)
        have = cached[1] if cached and cached[0] == version else {}
        missing = [r for r in missing if r not in have]
        if not missing or self.fetch is None or version is None:
            return
        fetched = await self.fetch(tenant_id, version, missing)
        self._cache[tenant_id] = (version, {**have, **{r: tuple(g) for r, g in fetched.items()}})


@dataclass
class Access:
    """`can` with a grid source. Services build one at startup."""

    # The workspace's Security team for a principal whose token names none: platform-service's own checks, which
    # read the workspace record. A service takes it from the token only.
    security_team: str | None = None
    grids: Grids = field(default_factory=Grids)

    def security_team_of(self, p: Principal) -> str | None:
        """The caller's workspace Security team, from their token (the workspace's record); None when it names none."""
        return p.security_team or self.security_team

    def roles_in(self, p: Principal, team: str) -> list[str]:
        """The role ids the person holds in `team`."""
        if p.access:
            return list(dict.fromkeys([*p.access.get(team, ()), *p.access.get(ANY_TEAM, ())]))
        role = p.roles.get(team)
        return list(builtin_roles_for(role, security_team=team == self.security_team_of(p))) if role else []

    def scope(self, p: Principal, area: str, action: str, team: str) -> Scope | None:
        """The widest scope the person's roles in `team` grant for the action, or None. While the workspace keeps chat
        threads private (`chatThreadsOwnerOnly`, on by default) a chat read is one's own whatever the grid says."""
        roles = self.roles_in(p, team)
        if (area, action) in SECRET_WRITES and team == self.security_team_of(p):
            # A role given through a group never writes secrets from the Security team (`access_role`).
            roles = [r for r in roles if not r.endswith(GROUP_SUFFIX)]
        roles = list(dict.fromkeys(base_role(r) for r in roles))
        # The token's stored grids decide for the roles it carries; others (a token issued without them) the cache.
        grids = self.grids.known(p.tenant_id, p.permission_version, [r for r in roles if r not in p.grids])
        grids |= {r: decode_grid(p.grids[r]) for r in roles if r in p.grids}
        scopes = {s for grants in grids.values() for a, x, s in grants if (a, x) == (area, action)}
        widest: Scope | None = next((s for s in SCOPES if s in scopes), None)
        if widest == "all" and (area, action) == ("chat", "view") and policy(p, "chatThreadsOwnerOnly"):
            return "own"
        return widest

    def _may_change_system(
        self, p: Principal, area: str, *, team: str | None, owner: str | None, what: str, from_any_team: bool
    ) -> None:
        try:
            self.can(p, area, "manage", team=team, owner=owner, what=what, from_any_team=from_any_team)
        except Forbidden as e:
            raise Forbidden(
                f"{what} is a system record the platform provisions; only an admin changes it.",
                code="system_record",
            ) from e

    def can(
        self,
        p: Principal,
        area: str,
        action: str,
        *,
        team: str | None = None,
        owner: str | None = None,
        not_by: Iterable[str | None] = (),
        requested_by: Iterable[str | None] = (),
        what: str = "this",
        from_any_team: bool = False,
        code: str = "role_required",
        protection: str | None = None,
        speaking_of: str | None = None,
        role: str | None = None,
        in_team: bool = False,
        shared: bool = False,
    ) -> Scope:
        """Returns the scope the caller holds, or raises 403. `shared` is true when the record names the caller at a
        level that covers the action; a role holding the action only at `shared` scope is refused without it, so a
        route that never reads an item's people never opens one through that scope. `team` is the team that owns the
        record (None: the team the request acts in, for a create); `owner` is the record's owner or creator (email),
        for `own` scope. `from_any_team` reads the role in `team` whatever team the request acts in: a review is
        decided by the role in the team that reviews it. `code` is the error code a role refusal carries, for a route
        that documented
        its own before `can` (`not_team_admin`, `builder_only`). `protection` is the record's: editing or
        deleting a `system` record also needs `<area>.manage`, which the grid gives admins and not builders; the
        provisioning service needs only its scopes, and its next run puts back the fields the template owns.
        `speaking_of` names the person when someone else asks on their behalf (an admin's Check access): a refusal then
        says "Maya asked for this" instead of "You asked for this". `role` is a role id the caller must also hold in
        the team (a review that names its reviewer): a membership name maps to it as `roles_in` reads it, and an `*`
        assignment counts in every team. A workspace Admin (an `*` Admin assignment) may decide for any named role; a
        team Admin holds only the roles the team gives them, so a review naming a compliance group waits for it.
        `in_team` holds a Security cell in the team instead, for a per-team setting a team's Admin changes."""
        you, your, own = (speaking_of, f"{speaking_of}'s", "their") if speaking_of else ("You", "Your", "your")
        if (area, action) not in _CELLS:
            raise ValueError(f"{area}.{action} is not in the catalogue")
        if protection == "system" and action in PROTECTED_ACTIONS and p.kind != "service":
            self._may_change_system(p, area, team=team, owner=owner, what=what, from_any_team=from_any_team)
        if p.kind == "service":
            return _service(p, area, action, team)
        deciding_in = team or p.team_id
        # Approve own requests is the Approvals · decide cell in the team that decides (Admin only by default); the
        # role-less dev caller holds it as it holds every cell, and an API key never does. A `shared` cell is not
        # enough: no request names who may approve their own. `not_by` (an earlier approver of a two-person decision, a
        # step's notDecidedBy) binds every holder.
        dev = p.auth_method == "dev" and not p.roles and not p.access
        may_decide = dev or (
            p.kind != "api_key"
            and deciding_in is not None
            and self.scope(p, *SELF_APPROVAL, deciding_in) in ("all", "own")
        )
        refused = [*not_by, *(requested_by if not may_decide else ())]
        # The names a person is recorded under: the email, the subject, and the services' `actor` (email, else subject,
        # else name) for a caller with neither, so a requester recorded by any of them is recognised.
        recorded = {p.email.lower(), p.sub.lower(), (p.email or p.sub or p.name).lower()} - {""}
        if any(n and n.lower() in recorded for n in refused):
            raise Forbidden(f"{you} asked for {what}, so someone else has to decide it.", code="own_request")
        if dev:
            # The dev header caller holds no role, so it passes every role rule; on a record with an owner it acts on
            # its own only, as every service treated it before `can` (chat reads, rule and knowledge changes).
            if owner is not None and owner.strip().lower() != p.email.strip().lower():
                raise Forbidden(
                    f"The dev caller changes only what it created; {what} is someone else's.", code="role_required"
                )
            return "all"
        if p.kind == "api_key":
            return _key(p, area, action, team=team, owner=owner, what=what)
        security = (area, action) in SECURITY_TEAM_ACTIONS and not in_team
        held_in = self.security_team_of(p) if security else team or p.team_id
        if held_in is None and security:
            raise Forbidden(
                f"This workspace names no Security team, so nobody may {action} {what}. A workspace admin names it.",
                code="no_security_team",
            )
        if held_in is None:
            raise Forbidden("Choose a team with the X-Team-Id header.", code="team_required")
        if not security and not from_any_team:
            _same_team(p, held_in, action, what)
        scope = self.scope(p, area, action, held_in)
        if scope is None:
            granting = granted_by(area, action, self._workspace_grids(p))
            raise Forbidden(
                f"{your} role cannot {action} {what}; {_who_can(granting)} can.",
                code=code,
                details={
                    "teamId": held_in,
                    "area": area,
                    "action": action,
                    "roles": list(dict.fromkeys(base_role(r) for r in self.roles_in(p, held_in))),
                    "grantedBy": [r.id for r in granting],
                },
            )
        if scope == "own" and owner is not None and owner.strip().lower() != p.email.strip().lower():
            raise Forbidden(
                f"{your} role lets you {action} only {own} own; {what} is someone else's.",
                code="role_required",
                details={"teamId": held_in, "area": area, "action": action, "scope": "own"},
            )
        if scope == "shared" and not shared:
            raise Forbidden(
                f"{your} role lets you {action} only what is shared with {'them' if speaking_of else 'you'}; "
                f"{what} is not.",
                code="not_shared",
                details={"teamId": held_in, "area": area, "action": action, "scope": "shared"},
            )
        if role is not None:
            # A step may name the membership (`approver`) as the console's role list shows it, or the role id.
            role = MEMBER_ROLE_TO_BUILTIN.get(role, role)
            held = [base_role(r) for r in self.roles_in(p, held_in)]
            if role not in held and ADMIN_ROLE not in (p.access or {}).get(ANY_TEAM, ()):
                named = BUILTIN_NAMES.get(role, role)
                raise Forbidden(
                    f"{what} waits for a {named} of {held_in}; {your.lower()} roles there do not include it.",
                    code="role_required",
                    details={"teamId": held_in, "area": area, "action": action, "role": role, "roles": held},
                )
        return scope

    def _workspace_grids(self, p: Principal) -> dict[str, tuple[Grant, ...]]:
        """The built-in roles' cells as this workspace holds them: the token's grids (platform-service puts every
        built-in role's there), else what the cache fetched, else the seed."""
        known = self.grids.known(p.tenant_id, p.permission_version, [r.id for r in BUILTIN_ROLES])
        return known | {r: decode_grid(g) for r, g in p.grids.items()}

    def may(self, p: Principal, area: str, action: str, **record: Any) -> bool:
        """`can` as a yes or no, for a response that tells the caller what they may do with a record."""
        try:
            self.can(p, area, action, **record)
        except Forbidden:
            return False
        return True


def granted_by(area: str, action: str, grids: Mapping[str, Iterable[Grant]] | None = None) -> list[BuiltinRole]:
    """The built-in roles that grant a cell, the narrowest first: a role holding fewer cells names the cell's purpose
    better than one holding every cell. `grids` are the workspace's own cells for the roles it names (an admin may have
    edited them), read as `effective_grids` reads them."""
    held = effective_grids(grids or {}, BUILTIN_GRIDS)
    return sorted(
        (r for r in BUILTIN_ROLES if any((a, x) == (area, action) for a, x, _ in held[r.id])),
        key=lambda r: len(held[r.id]),
    )


def who_can(area: str, action: str) -> str:
    """Who holds a cell, in the words a sentence reads: "a Builder or Admin"."""
    return _who_can(granted_by(area, action))


def _who_can(roles: list[BuiltinRole]) -> str:
    """The roles that grant a cell, in the words a refusal reads: "a Builder or Admin"."""
    names = [r.name for r in roles]
    if not names:
        return "no role"
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"
    return f"{'an' if listed[0] in 'AEIOU' else 'a'} {listed}"


def _same_team(p: Principal, team: str, action: str, what: str) -> None:
    if p.team_id != team:
        raise Forbidden(
            f"{what} belongs to another team; switch to that team to {action} it.",
            code="team_forbidden",
            details={"teamId": team},
        )


def _service(p: Principal, area: str, action: str, team: str | None) -> Scope:
    if f"{area}:{action}" not in p.scopes:
        raise Forbidden(
            f"This service token does not hold the {area}:{action} scope.",
            code="scope_required",
            details={"scope": f"{area}:{action}"},
        )
    if team is not None:
        if p.team_id is None:
            # A token with no team acts tenant-wide only (a scan verdict); a team's record needs the team signed in.
            raise Forbidden("A service token for a team's record names that team.", code="team_required")
        _same_team(p, team, action, "this record")
    return "all"


def _key(p: Principal, area: str, action: str, *, team: str | None, owner: str | None, what: str) -> Scope:
    scope = KEY_GRANTS.get((area, action))
    if scope is None:
        raise Forbidden(
            f"An API key cannot {action} {what}; a person with the role must.",
            code="role_required",
            details={"area": area, "action": action},
        )
    _same_team(p, team or str(p.team_id), action, what)
    # A key's runs record `key:<id>`; older ones its creator's email.
    mine = {p.email.strip().lower(), *([f"key:{p.key_id}".lower()] if p.key_id else [])}
    if scope == "own" and owner is not None and owner.strip().lower() not in mine:
        raise Forbidden(f"An API key may {action} only what it started.", code="role_required")
    return scope


DEFAULT = Access()


def can(
    p: Principal,
    area: str,
    action: str,
    *,
    team: str | None = None,
    owner: str | None = None,
    not_by: Iterable[str | None] = (),
    requested_by: Iterable[str | None] = (),
    what: str = "this",
    from_any_team: bool = False,
    code: str = "role_required",
    protection: str | None = None,
    role: str | None = None,
    in_team: bool = False,
    shared: bool = False,
) -> Scope:
    """`Access.can` with built-in grids and the Security team the token names."""
    return DEFAULT.can(
        p,
        area,
        action,
        team=team,
        owner=owner,
        not_by=not_by,
        requested_by=requested_by,
        what=what,
        from_any_team=from_any_team,
        code=code,
        protection=protection,
        role=role,
        in_team=in_team,
        shared=shared,
    )


# A system record refuses these to anyone but the provisioner; viewing, running and deciding stay open.
PROTECTED_ACTIONS = frozenset({"edit", "delete"})
PROTECTIONS = ("system", "managed")


def require_provisioner(p: Principal, area: str) -> None:
    """Only the provisioning service sets a record's `templateId` or `protection`: a service token holding
    `<area>:provision`. A person or an API key sending either field is refused, so nobody locks a record or takes over a
    template's slot."""
    if p.kind != "service" or f"{area}:provision" not in p.scopes:
        raise Forbidden(
            f"Only the provisioning service sets a template id or protection on {area}.", code="provisioner_only"
        )
