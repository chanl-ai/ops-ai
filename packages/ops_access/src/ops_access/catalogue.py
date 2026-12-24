"""Roles as data: the fixed catalogue of areas and actions, the five seeded roles people are given (`SEEDED_ROLES`),
the two grids attached by rule (Security admin, Owner), and how a person's assignments add up to what they may do in
each team.

Areas and actions are fixed in code; a role is a set of (area, action, scope) rows over them, and scope `own` means only
records the person created or owns. A role is given through assignments, each in one team or in every team
(`ANY_TEAM`), to a person, a team or a group the person is in. What they may do in a team is the union of the
unexpired assignments that apply there; `all` beats `own` when two roles grant the same action. A group's assignment
never carries a privileged cell (`PRIVILEGED`, `privileged_cells`).

platform-service stores these rows and seeds the built-in roles from here (migrations 0006-0008 keep their own frozen
copy); every service decides with `ops_access.can`, which reads this module. The built-in grid equals what the
services' own checks allowed before they called `can` (`scripts/tests/test_builtin_roles_match_checks.py`).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from importlib import resources
from typing import Literal

AREAS = (
    "agents",
    "workflows",
    "skills",
    "guardrails",
    "widgets",
    # Saved test cases and their runs on agents, skills and workflows, and the Evals page that reads them: every team
    # role but chat user reads; `run` (save cases, run them) is the builders' and admins'.
    "evals",
    "knowledge",
    "tools",
    "secrets_egress",
    # How the platform signs in to each system: every member reads them; `manage` (create, change, set secret
    # parts, sign in) is the admins' by default.
    "connections",
    "files",
    # The team's watched folders, which copy an app's folders into Files for every member (files-service
    # /v1/watches). Only `manage` is checked: adding, changing, checking and deleting a watch, Admin's and Builder's by
    # default. Reading a watch follows files.view, so no role is given watches.view.
    "watches",
    # What documents-service reads from a file: document types, extractions, corrections. `run` extracts;
    # `edit` keeps types and corrects fields; `delete` purges what was derived from a deleted file (a workflow asks).
    "documents",
    "chat",
    # What agents remember about a person: edited (corrected or forgotten) by that person only.
    "memory",
    "reviews",
    # The team's approval rules: who answers before an agent changes an app, and whether whoever asked may also
    # decide, per area. `manage` is held in the team (a team admin by default, tickable on a custom role), inside the
    # floor the Security team sets (`approvalsFloor`).
    "approvals",
    "cases",
    "deployments",
    "settings",
    "access",
    "audit",
    # The team's activity log of tool calls: who called which tool, as whom, and what came back (tools-service
    # GET /v1/executions). It names people, so viewers do not read it; reviewers, builders and admins do.
    "activity",
    # The calls made through the team's MCP links (a link's Calls tab, tools-service GET /v1/executions?link=): every
    # member reads the calls they made themselves (`own`); builders and admins read everyone's.
    "mcp",
    # The team's webhooks (endpoint addresses and delivery history) and its usage and cost: team-admin data, held by
    # admins only by default.
    "webhooks",
    "usage",
    # The workspace itself: `manage` transfers, closes and restores it. Only Owner holds it, one person per
    # workspace, moved only by a transfer; Admin's every-cell grid leaves it out.
    "workspace",
    # What applies to the whole install, which serves one account: `manage` creates and re-points model aliases (every
    # team's agents run on them). Only Owner holds it, the install's first admin; a workspace Admin reads them only.
    "install",
    # The team's own choices on Settings, General, which apply to everyone in the team: `manage` sets the default
    # agent every member's new chat starts on. Admin's by default, and tickable on a custom role; builders do not
    # hold it (D59 keeps the team's settings with its admins). Reading the default needs no cell.
    "team",
    # AI Risk: the team's risk projects, assessments, register, drafts and sign-off. One cell, `manage`, opens all of
    # it (decided 2026-12-20); Admin holds it, and a custom role may carry it. Viewers and builders hold none.
    "risk",
)
ACTIONS = ("view", "create", "edit", "publish", "delete", "run", "decide", "manage")
# `shared`: only the items shared with the person by name (a knowledge base naming them), at the level the item gives.
# A route that does not read the item's people refuses it (`Access.can`), so the scope never opens a whole team.
Scope = Literal["all", "own", "shared"]
SCOPES: tuple[Scope, ...] = ("all", "own", "shared")
# The widest first: `all` beats `own`, which beats `shared`, when two roles grant one action.
_SCOPE_RANK: Mapping[str, int] = {"all": 0, "own": 1, "shared": 2}

# An assignment whose team is this applies in every team its subject belongs to.
ANY_TEAM = "*"

# These are held in the workspace's Security team (its record, named in the token) whichever team the request acts
# in: the egress list and workspace-wide secrets (`manage`), a module's security review and storage settings decide
# what every team's tools may reach, so a role in any other team grants none of them (tools-service `security_admin`,
# files-service `storage_admin`). A team's own secrets are created, edited and deleted in that team; the
# `securityTeamAddsSecrets` policy moves those writes back here.
SECURITY_TEAM_ACTIONS = frozenset(
    {
        ("secrets_egress", "manage"),
        ("secrets_egress", "decide"),
        ("settings", "view"),
        ("settings", "manage"),
    }
)

Grant = tuple[str, str, Scope]

# Areas that carry one action only: a role may hold that action and no other in the area.
ONE_ACTION_AREAS: Mapping[str, str] = {"risk": "manage"}


def in_catalogue(area: str, action: str) -> bool:
    """Whether (area, action) is a cell of the catalogue: a known area and action, and the only action of a one-action
    area."""
    return area in AREAS and action in ACTIONS and ONE_ACTION_AREAS.get(area, action) == action


def _all(area: str, *actions: str) -> list[Grant]:
    return [(area, action, "all") for action in actions]


# Every member reads these today: no service checks a role or owner on these reads. Chat is not one of them: a chat
# thread is read by the person who started it only, admins included (agents-service `chat_threads.owned_by`).
_READS: list[Grant] = [
    (area, "view", "all")
    for area in AREAS
    if area
    not in (
        "settings",
        "audit",
        "activity",
        "mcp",
        "webhooks",
        "usage",
        "chat",
        "memory",
        "workspace",
        "watches",
        "install",
        "team",
        "risk",
    )
]
_DEFINITIONS = ("agents", "workflows", "skills", "guardrails", "widgets", "tools")
# Decided by a reviewer or admin of the reviewing team; a module access approval by an approver or admin of the
# acting team (tools-service `_needs_role(who, APPROVES, ...)`).
_DECIDES: list[Grant] = [(area, "decide", "all") for area in (*_DEFINITIONS, "chat", "reviews")]
# Anyone in the team uploads, deletes an unreferenced file and chats with the team's agents; the creator of a skill or
# guardrail deletes it and the starter of a run cancels it, whatever their role now.
_MEMBER: list[Grant] = [
    *_all("files", "create", "delete"),
    # Anyone in the team reads a file into fields and keeps the team's document types and samples.
    *_all("documents", "edit", "run"),
    ("chat", "run", "all"),
    # One's own conversations: read them, and rename, pin, rate, set and hide them. The change cells are their own so a
    # team can untick hiding for a role; every change route reads under chat.view first, so the owner-only cap holds.
    ("chat", "view", "own"),
    ("chat", "edit", "own"),
    ("chat", "delete", "own"),
    ("memory", "edit", "own"),
    ("mcp", "view", "own"),
    ("skills", "delete", "own"),
    ("guardrails", "delete", "own"),
    ("cases", "manage", "own"),
    # Anyone in the team opens a case and works it: status, assignee, notes. Closing it is cases.manage.
    *_all("cases", "create", "edit"),
]
# Builders do everything in their team except people and access, the workspace's settings, and the team's webhooks,
# usage and own settings (`team`), which stay team-admin data (D59): connections, secrets and auth configs included,
# which builders read (`_READS`) and admins change, except a team's own secrets (`_TEAM_SECRETS`). What agents
# remember about a person stays that person's to edit.
_NOT_BUILDERS = (
    "access", "settings", "workspace", "install", "webhooks", "usage", "connections", "secrets_egress", "approvals",
    "team", "risk",
)  # fmt: skip
# A team's builders add, change and remove that team's own secrets (the Security team keeps the egress list and
# workspace-wide secrets, `manage`); the `securityTeamAddsSecrets` policy moves the team's writes back to Security.
_TEAM_SECRETS: list[Grant] = _all("secrets_egress", "create", "edit", "delete")
_BUILDS: list[Grant] = [
    (area, action, "own" if (area, action) == ("memory", "edit") else "all")
    for area in AREAS
    if area not in _NOT_BUILDERS
    for action in ACTIONS
]


@dataclass(frozen=True)
class BuiltinRole:
    id: str
    name: str
    description: str
    grants: tuple[Grant, ...]


def _merge(*parts: Iterable[Grant]) -> tuple[Grant, ...]:
    """One row per (area, action), the widest scope kept (`_SCOPE_RANK`), in catalogue order."""
    best: dict[tuple[str, str], Scope] = {}
    for area, action, scope in (g for part in parts for g in part):
        held = best.get((area, action))
        if held is None or _SCOPE_RANK[scope] < _SCOPE_RANK[held]:
            best[(area, action)] = scope
    order = {(a, x): (AREAS.index(a), ACTIONS.index(x)) for a in AREAS for x in ACTIONS}
    return tuple((a, x, s) for (a, x), s in sorted(best.items(), key=lambda kv: order[kv[0]]))


# The areas only Owner holds, left out of Admin's every-cell grid: the workspace itself and the install it runs on.
OWNER_AREAS = ("workspace", "install")
# The cells only Owner holds; a custom role or another built-in role is refused them.
OWNER_CELLS = frozenset({("workspace", "manage"), ("install", "manage")})

ADMIN = BuiltinRole(
    "admin",
    "Admin",
    # Every area and action; the description is shown to people on Access, Roles.
    "Everything in the team: every area and action. Actions held in the Security team still need a role there.",
    # Admins read the team's chat threads only where the workspace turns chatThreadsOwnerOnly off (can() caps the
    # read at their own while it is on); what agents remember about a person is that person's to edit.
    tuple(
        (area, action, "own" if (area, action) == ("memory", "edit") else "all")
        for area in AREAS
        if area not in OWNER_AREAS
        for action in ACTIONS
        if in_catalogue(area, action)
    ),
)
BUILDER = BuiltinRole(
    "builder",
    "Builder",
    "Everything in the team except people and access and the workspace's settings.",
    _merge(_READS, _MEMBER, _BUILDS, _TEAM_SECRETS),
)
REVIEWER = BuiltinRole(
    "reviewer",
    "Reviewer",
    "Reads the team's work and decides its reviews; in the Security team, decides module security reviews.",
    _merge(
        _READS, _MEMBER, _DECIDES, _all("cases", "manage"), _all("secrets_egress", "decide"), _all("activity", "view")
    ),
)
VIEWER = BuiltinRole(
    "viewer",
    "Viewer",
    "Reads the team's work and chats with its agents.",
    _merge(_READS, _MEMBER),
)
SECURITY_ADMIN = BuiltinRole(
    "security_admin",
    "Security admin",
    "Changes egress, secrets and storage settings for every team, and decides module security reviews.",
    _merge(
        _all("secrets_egress", "view", "create", "edit", "delete", "manage", "decide"),
        _all("settings", "view", "manage"),
        _all("activity", "view"),
    ),
)
# A person who only chats. It chats with the agents published to its team and sees only its
# own threads. It is granted on its own, or as the membership role `chat_user`, given like any other membership role:
# by a first SSO sign-in, an invite or a role change (`INVITE_ROLES`).
CHAT_USER = BuiltinRole(
    "chat_user",
    "Chat user",
    "Chats with the agents published to the team and sees only their own threads; nothing else.",
    _merge(
        [
            ("chat", "view", "own"),
            ("chat", "edit", "own"),
            ("chat", "delete", "own"),
            ("chat", "run", "all"),
            ("memory", "edit", "own"),
        ]
    ),
)
# The workspace's one owner, assigned in every team (`ANY_TEAM`) to its first admin
# and moved only by a transfer. It holds the workspace cell and nothing else; the owner is an account admin as well.
# `install.manage` is not in this seed: platform-service writes it into the Owner grid of the install's own account
# alone (`INSTALL_CELL`, roles page E59), so an account with no stored grid, or any other account, holds no install
# right.
OWNER = BuiltinRole(
    "owner",
    "Owner",
    "Transfers, closes and restores the workspace. One person holds it, and only a transfer moves it.",
    (("workspace", "manage", "all"),),
)
# The cell only the install's own account's Owner holds: changing the shared default model every account may call.
INSTALL_CELL: Grant = ("install", "manage", "all")


def _manifest_roles(app: str) -> tuple[BuiltinRole, ...]:
    """The built-in roles an app declares in `manifests/<app>.json`. A cell outside the catalogue or an unknown scope
    fails the import, so a wrong manifest never ships a role that grants something else."""
    raw = json.loads(resources.files("ops_access").joinpath("manifests", f"{app}.json").read_text(encoding="utf-8"))
    out: list[BuiltinRole] = []
    for r in raw["roles"]:
        grants: list[Grant] = []
        for g in r["grants"]:
            area, action, scope = str(g["area"]), str(g["action"]), str(g["scope"])
            if not in_catalogue(area, action) or scope not in SCOPES:
                raise ValueError(f"manifest {app}: {r['id']} grants {area}.{action} at {scope}, outside the catalogue")
            grants.append((area, action, scope))
        out.append(BuiltinRole(str(r["id"]), str(r["name"]), str(r["description"]), _merge(grants)))
    return tuple(out)


# Project contributor (AI Risk): a person who works on the knowledge of the projects they are named on, and nothing
# else in the team; it holds no AI Risk cell (decided 2026-12-23).
(PROJECT_CONTRIBUTOR,) = _manifest_roles("risk")
BUILTIN_ROLES = (ADMIN, BUILDER, REVIEWER, VIEWER, SECURITY_ADMIN, CHAT_USER, OWNER, PROJECT_CONTRIBUTOR)
BUILTIN_IDS = frozenset(r.id for r in BUILTIN_ROLES)
# The roles a new workspace starts with and people are given, each editable and reset to this seed. Security admin and
# Owner are seeded too but attached by rule, never picked: Security admin comes with Admin of the Security team, Owner
# with the workspace's one owner.
SEEDED_ROLES = (ADMIN, BUILDER, REVIEWER, VIEWER, CHAT_USER)
# The built-in roles whose cells are never edited: Admin holds every cell, and Security admin and Owner, attached by
# rule, carry privileged cells (`PRIVILEGED`), so an edit could never widen them safely and emptying one would only
# hide what the seed still grants. Reset still puts any of them back to its seed.
FIXED_ROLES = frozenset({ADMIN.id, SECURITY_ADMIN.id, OWNER.id})

# "Approve own requests": a person holding this cell in the deciding team may decide a request they asked for. Admin
# holds it; any other role only where someone ticked it, never by copying a role or through a sign-in group.
SELF_APPROVAL: tuple[str, str] = ("approvals", "decide")

# Cells a group's assignment never carries, so editing a group at the identity provider never makes anyone an admin:
# changing who may do what (every `access` action but reading it, which every member holds), the workspace itself, and
# what every team may reach (the Security team's actions).
# `secrets_egress.decide` (a module's security review) counts only where it grants something, in the Security team or
# every team, so a group may still give Reviewer in an ordinary team.
PRIVILEGED = frozenset(
    {
        *(("access", action) for action in ACTIONS if action != "view"),
        *OWNER_CELLS,
        *SECURITY_TEAM_ACTIONS,
        SELF_APPROVAL,
    }
)
_ONLY_IN_SECURITY_TEAM = frozenset({("secrets_egress", "decide")})

# A team's secret writes. With `securityTeamAddsSecrets` on they are decided by the role held in the Security team, so
# a role an identity provider's group puts there (or in every team) must not carry them into it: the token names such
# a role `<role>@group` (`access_role`), which holds the role's cells everywhere but these in the Security team.
SECRET_WRITES = frozenset(("secrets_egress", action) for action in ("create", "edit", "delete"))
GROUP_SUFFIX = "@group"

# Cells an API key may never hold, whatever its maker holds: the privileged cells above (making, revoking or widening
# keys and inviting people, the workspace, the install, the Security team's actions), managing the team, and writing a
# team's secrets. Data only until keys carry cells; the register's KEY_NEVER row records it.
KEY_NEVER = frozenset({*PRIVILEGED, ("team", "manage"), *SECRET_WRITES})


def access_role(role_id: str, via: str) -> str:
    """The role id a token's `access` claim carries for an assignment: a role given through a group is
    `<role>@group`, every other assignment its own id."""
    return f"{role_id}{GROUP_SUFFIX}" if via == "group" else role_id


def base_role(role_id: str) -> str:
    """The role whose grid a token's role id reads (`builder@group` reads Builder's)."""
    return role_id.removesuffix(GROUP_SUFFIX)


def privileged_cells(grants: Iterable[Grant], *, team: str, security_team: str | None) -> list[str]:
    """The privileged cells (`area.action`) a role would carry if a group were given it in `team` (a team id or
    `ANY_TEAM`); empty when a group may be given it there."""
    where_it_counts = team in (ANY_TEAM, security_team)
    return sorted(
        {
            f"{a}.{x}"
            for a, x, _ in grants
            if (a, x) in PRIVILEGED and ((a, x) not in _ONLY_IN_SECURITY_TEAM or where_it_counts)
        }
    )


# members.role to the built-in role it becomes; the stored value `approver` is shown as Reviewer.
MEMBER_ROLE_TO_BUILTIN = {
    "admin": "admin",
    "builder": "builder",
    "approver": "reviewer",
    "viewer": "viewer",
    "chat_user": "chat_user",
}
# The membership roles an invite or a role change may give: every stored value, Chat user among them.
INVITE_ROLES = tuple(MEMBER_ROLE_TO_BUILTIN)
# The membership roles by rank, lowest first. Where two rules give one person different roles in a team (sign-in group
# rules), the higher one wins; Reviewer (`approver`) outranks Builder, and admin is the highest.
MEMBER_ROLES_BY_RANK = ("chat_user", "viewer", "builder", "approver", "admin")


def builtin_roles_for(member_role: str, *, security_team: bool) -> tuple[str, ...]:
    """The built-in roles a membership grants in its team. An admin of the Security team is also Security admin there,
    since that is who tools-service and files-service let change egress, secrets and storage today."""
    role = MEMBER_ROLE_TO_BUILTIN.get(member_role)
    if role is None:
        return ()
    return (role, SECURITY_ADMIN.id) if security_team and role == ADMIN.id else (role,)


@dataclass(frozen=True)
class Assignment:
    role_id: str
    role_name: str
    team_id: str  # a team id, or ANY_TEAM
    via: Literal["person", "team", "group"]
    expires_at: str | None = None


@dataclass
class Granted:
    scope: Scope
    roles: list[dict[str, str]] = field(default_factory=list[dict[str, str]])


def active(assignments: Iterable[Assignment], now: str) -> list[Assignment]:
    """Unexpired assignments; ISO-8601 UTC strings compare in time order."""
    return [a for a in assignments if a.expires_at is None or a.expires_at > now]


def effective(
    assignments: Iterable[Assignment], grids: Mapping[str, Iterable[Grant]], teams: Iterable[str], now: str
) -> dict[str, dict[tuple[str, str], Granted]]:
    """Per team, every (area, action) the person may take, its widest scope, and each role that grants it. `teams` are
    the teams the person belongs to; an assignment in one team counts there even when they are not a member."""
    live = active(assignments, now)
    team_ids = list(dict.fromkeys([*teams, *(a.team_id for a in live if a.team_id != ANY_TEAM)]))
    out: dict[str, dict[tuple[str, str], Granted]] = {}
    for team in team_ids:
        held: dict[tuple[str, str], Granted] = {}
        for a in live:
            if a.team_id not in (team, ANY_TEAM):
                continue
            for area, action, scope in grids.get(a.role_id, ()):
                g = held.setdefault((area, action), Granted(scope))
                if scope == "all":
                    g.scope = "all"
                role = {"id": a.role_id, "name": a.role_name, "via": a.via}
                if role not in g.roles:
                    g.roles.append(role)
        out[team] = held
    return out


def scope_in(
    assignments: Iterable[Assignment],
    grids: Mapping[str, Iterable[Grant]],
    *,
    team: str,
    area: str,
    action: str,
    now: str,
) -> Scope | None:
    """The widest scope the person holds for one action in one team, or None."""
    g = effective(assignments, grids, [team], now).get(team, {}).get((area, action))
    return g.scope if g else None


# A grid as a token carries it: area to the actions it grants, one letter each, upper case for `own`, so a person's
# roles fit in the token every service reads (a full grid is about 300 characters).
_LETTER = {
    "view": "v",
    "create": "c",
    "edit": "e",
    "publish": "p",
    "delete": "d",
    "run": "r",
    "decide": "x",
    "manage": "m",
}
_ACTION_OF = {v: k for k, v in _LETTER.items()}


# `shared` cells travel under their own key, `<area>~shared`: a service built before the scope existed skips an area it
# does not know, so it refuses the cell instead of reading it as `all`.
_SHARED_KEY = "~shared"


def encode_grid(grants: Iterable[Grant]) -> dict[str, str]:
    out: dict[str, str] = {}
    for area, action, scope in grants:
        letter = _LETTER[action]
        key = f"{area}{_SHARED_KEY}" if scope == "shared" else area
        out[key] = out.get(key, "") + (letter.upper() if scope == "own" else letter)
    return out


def decode_grid(claim: Mapping[str, str]) -> tuple[Grant, ...]:
    """The grants an encoded grid holds; an area or letter outside the catalogue is left out."""
    out: list[Grant] = []
    for key, letters in claim.items():
        shared = key.endswith(_SHARED_KEY)
        area = key.removesuffix(_SHARED_KEY)
        if area not in AREAS:
            continue
        for ch in str(letters):
            action = _ACTION_OF.get(ch.lower())
            if action is not None:
                out.append((area, action, "shared" if shared else "own" if ch.isupper() else "all"))
    return tuple(out)
