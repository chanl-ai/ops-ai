"""Request and response models for platform-service. Requests refuse unknown fields (I5), and none names a tenant or
team (I1): both come from the identity."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator

from ops_access.catalogue import INVITE_ROLES
from ops_identity import KeyScope
from ops_service_kit.flags import FlagName
from ops_service_kit.http import In, ListResult, Out
from ops_service_kit.names import Name, Name80


class SignIn(In):
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    password: str = Field(max_length=200)


class Refresh(In):
    refresh_token: str = Field(min_length=10, max_length=200)


class StepUpIn(In):
    password: str = Field(max_length=200)


class StepUpOut(Out):
    token: str
    expires_at: str


class Introspect(In):
    api_key: str = Field(min_length=1, max_length=200)


class PermissionVersionOut(Out):
    # Rises with every role, grid, assignment, membership or policy change; a person's token older than it is refused.
    permission_version: int


class AuditPayload(In):
    action: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_.]*$")
    target_kind: str = Field(min_length=1, max_length=40)
    target_id: str = Field(min_length=1, max_length=64)
    request_id: str | None = Field(default=None, max_length=64)
    detail: dict[str, Any]


class AuditEventIn(In):
    """One audit entry another service recorded in its outbox (ops_store.audit), as its relay delivers it. The tenant
    and team are the service token's."""

    name: Literal["audit.recorded"]
    key: str = Field(min_length=8, max_length=64, pattern=r"^aud_[A-Za-z0-9]+$")
    actor: str = Field(min_length=1, max_length=320)
    payload: AuditPayload


class AuditEventOut(Out):
    id: str
    written: bool


class ActingForIn(In):
    """The person a tool call acts for, by the email a run or chat turn records; the team is the service token's."""

    email: str = Field(min_length=3, max_length=320)
    # The service the token is to be sent to; unset, the calling service's default (acting_for.AUDIENCES).
    audience: str | None = Field(default=None, max_length=32)


class ActingForOut(Out):
    token: str
    expires_at: str


class KeyTarget(Out):
    """What an API key may start, or the one MCP link it opens (`mcp_link`, read only). `version` pins a workflow
    version; null runs the live one."""

    kind: Literal["agent", "workflow", "mcp_link"]
    id: str = Field(min_length=1, max_length=64)
    version: int | None = Field(default=None, ge=1)


class KeyRef(Out):
    id: str
    target: KeyTarget | None


class Principal(Out):
    kind: Literal["person", "api_key", "service"]
    sub: str
    email: str
    name: str
    tenant_id: str
    team_id: str | None
    team_ids: list[str]
    roles: dict[str, str]
    scopes: list[str]
    auth_method: str
    # The tenant's access policies; a missing key has its open default.
    policies: dict[str, Any] = Field(default_factory=dict[str, Any])
    # An API key's id and what it may start; None for a person.
    api_key: KeyRef | None = None


class SessionOut(Out):
    token: str
    refresh_token: str
    expires_at: str
    principal: Principal


class Jwk(BaseModel):
    """A public key as RFC 7517 names its fields, so they stay snake-free and unaliased."""

    model_config = ConfigDict(extra="forbid")
    kty: str
    crv: str
    x: str
    kid: str
    alg: str
    use: str


class Jwks(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keys: list[Jwk]


class Health(Out):
    status: str


# The membership roles an invite or a role change may give, from the catalogue (Chat user among them, E31).
ROLE = rf"^({'|'.join(INVITE_ROLES)})$"
MEMBER_ID = r"^mem_[A-Za-z0-9_-]{1,60}$"
EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class MeUser(Out):
    id: str
    email: str
    name: str


class MeTeam(Out):
    id: str
    name: str
    role: str


class WorkspaceStateOut(Out):
    """The workspace's owner and status: `purgeAfter` is when a closed workspace's records go, else null."""

    owner_user_id: str | None
    status: Literal["active", "suspended", "closed", "purging", "purged"]
    purge_after: str | None


class FlagOut(Out):
    """One feature flag of the install: on only when the install config names it in OPS_FLAGS."""

    name: FlagName
    description: str
    on: bool


class Me(Out):
    user: MeUser
    # What the person may do in each of their teams, the same answer as /v1/me/permissions.
    permissions: PermissionsOut
    tenant_id: str
    # The workspace's name, for the console's header; null when it has none, so no id is shown in its place.
    tenant_name: str | None
    teams: list[MeTeam]
    # The tenant's access policies now, every key with its value.
    policies: dict[str, Any]
    # The team that holds the Security team's actions in this workspace; null when it names none.
    security_team_id: str | None
    workspace: WorkspaceStateOut
    # Every flag in the registry with whether this install turns it on; the console hides a feature whose flag is off.
    flags: list[FlagOut]


class TeamName(Out):
    id: str
    name: str


class PersonName(Out):
    id: str
    email: str
    name: str


class TeamOut(Out):
    id: str
    name: str
    owner_groups: list[str]
    scope: str
    role: str
    member_count: int


TEAM_NAME = r"^\S(.{0,78}\S)?$"


class TeamIn(In):
    name: str = Field(min_length=1, max_length=80, pattern=TEAM_NAME)
    # The first admin: the email of an active person of the workspace.
    admin: str = Field(min_length=3, max_length=320, pattern=EMAIL)


class TeamRenameIn(In):
    name: str = Field(min_length=1, max_length=80, pattern=TEAM_NAME)


class WorkspaceRenameIn(In):
    """The workspace's display name: the bank's or organisation's name people see in the console."""

    name: str = Field(min_length=1, max_length=80, pattern=TEAM_NAME)


class WorkspaceNameOut(Out):
    id: str
    name: str


class TransferIn(In):
    """The account admin who becomes the workspace's owner."""

    user_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class WorkspaceCloseIn(In):
    """The workspace's name, typed by its owner to confirm the delete."""

    name: Name80


class TeamDeleteCheckOut(Out):
    """Whether a team may be deleted now and why not: the Delete card reads it in one call."""

    team_id: str
    status: str
    security: bool
    # Days until an archived team may be deleted; null while it is active.
    days_left: int | None
    # False when agents-service did not answer; Delete is then off.
    usage_known: bool
    live_workflows: list[str]
    runs_in_progress: int
    can_delete: bool


class WorkspaceTeamOut(Out):
    """A team as a workspace admin sees it: counts joined by the service."""

    id: str
    name: str
    status: Literal["active", "archived"]
    scope: str
    created_at: str
    archived_at: str | None
    member_count: int
    admin_count: int
    # The workspace's Security team, which cannot be archived.
    security: bool


class WorkspaceTeamsIn(In):
    security_team: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    # Null: no default team; new people join only the team something else names.
    default_team: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class SignInSecretIn(In):
    value: SecretStr = Field(min_length=1, max_length=4000)


class SignInSecretOut(Out):
    name: str
    version: int
    created_by: str
    created_at: str
    rotated_at: str | None


class PeopleCountOut(Out):
    count: int


class WorkspaceTeamsOut(Out):
    # Null: the workspace names no Security team, and nobody holds its actions.
    security_team: str | None
    default_team: str | None


class MemberOut(Out):
    id: str
    name: str
    email: str
    role: str
    team_id: str
    team: str
    status: Literal["active", "invited"]
    invited_at: str | None = None
    # The person's own id once they have joined (null for an invite): what their person page is keyed by.
    user_id: str | None = None
    # Roles the person holds in every team (`*`), by name: where access beyond their team role comes from.
    workspace_roles: list[str] = Field(default_factory=list[str])
    # Active, but with no provider link and no password in a workspace that signs in only through a provider: they
    # cannot sign in until a new invite (`/v1/settings/members/reinvite`) links them.
    needs_invite: bool = False
    # Would need an invite, but manages access or is on the break-glass list: a link invite never opens their
    # account, so they link from their own session after a password reset.
    links_own_session: bool = False


class InviteIn(In):
    emails: list[Annotated[str, StringConstraints(pattern=EMAIL, max_length=320)]] = Field(min_length=1, max_length=50)
    role: str = Field(pattern=ROLE)
    # None rather than false by default, so the TypeScript SDK's type leaves it out of what a caller must send.
    renew: bool | None = Field(
        default=None,
        description="Gives a person who is invited and has not joined a fresh link with this role, and ends the link "
        "they had; without it they are skipped `already_invited`",
    )


class RoleIn(In):
    ids: list[Annotated[str, StringConstraints(pattern=MEMBER_ID)]] = Field(min_length=1, max_length=100)
    role: str = Field(pattern=ROLE)


class CellIn(In):
    area: str = Field(min_length=1, max_length=32)
    action: str = Field(min_length=1, max_length=16)
    scope: Literal["all", "own"] = "all"


class RoleCellsIn(In):
    # Every cell the role holds after the save; a cell left out is no longer granted.
    permissions: list[CellIn] = Field(max_length=400)


class RoleCreateIn(In):
    name: Name80
    description: str = Field(default="", max_length=500)
    # Start from another role's cells (less those a custom role may not hold), or from `permissions`, or from none.
    copy_of: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    permissions: list[CellIn] | None = Field(default=None, max_length=400)


class RolePatchIn(In):
    name: Name80
    description: str | None = Field(default=None, max_length=500)


class DeleteIn(In):
    ids: list[Annotated[str, StringConstraints(pattern=MEMBER_ID)]] = Field(min_length=1, max_length=100)


class Skip(Out):
    id: str
    reason: str


class BulkOut(Out):
    updated: list[str]
    skipped: list[Skip]


class InviteLink(Out):
    member_id: str
    email: str
    token: str


class InviteSkip(Skip):
    email: str


class InviteBulkOut(Out):
    """Each list in the order the emails were sent."""

    updated: list[str]
    skipped: list[InviteSkip]
    invites: list[InviteLink]


class Mailed(Out):
    member_id: str
    email: str


class ReinviteBulkOut(BulkOut):
    """Who a link invite was mailed to; the link itself goes only to their mailbox."""

    mailed: list[Mailed]


class ReinviteIn(In):
    # Omitted: every member of the team who needs a new invite.
    ids: list[Annotated[str, StringConstraints(pattern=MEMBER_ID)]] | None = Field(
        default=None, min_length=1, max_length=100
    )


class InvitePreview(Out):
    token: str
    email: str
    team_id: str
    team: str
    role: str
    invited_by: str | None = Field(description="Who sent it; null when that person is gone")
    existing_account: bool = Field(description="The email already has an account: accept while signed in as it")
    invited_at: str
    expires_at: str
    state: Literal["pending", "expired", "accepted"]


class AcceptIn(In):
    name: Name
    # Set for a new person in a workspace that signs in by password; stored as a hash.
    password: str | None = Field(default=None, max_length=200)


class ApiKeyOut(Out):
    id: str
    name: str
    prefix: str
    scopes: list[Literal["read", "write"]]
    created_by: str
    created_at: str
    last_used_at: str | None
    expires_at: str | None
    team: str
    status: Literal["active", "revoked", "disabled"]
    target: KeyTarget | None = None


class ApiKeySummary(Out):
    """A key as another service lists it: what it serves and whether it works."""

    id: str
    name: str
    prefix: str
    team_id: str
    status: Literal["active", "revoked", "disabled"]
    target: KeyTarget | None
    last_used_at: str | None
    expires_at: str | None
    created_at: str
    # Raised by every write and carried by its `api_key.changed` event, so a copy keeps whichever state is newer.
    revision: int


class KeyTargetIn(In):
    kind: Literal["agent", "workflow", "mcp_link"]
    id: str = Field(min_length=1, max_length=64)
    version: int | None = Field(default=None, ge=1)


class ApiKeyIn(In):
    name: Name
    scopes: list[KeyScope] = Field(min_length=1, max_length=2)
    expires_in_days: int | None = Field(default=None, ge=1, le=730)
    # The one agent or workflow the key may start; left out, any live workflow of the team.
    target: KeyTargetIn | None = None


class ScopeOption(Out):
    value: KeyScope
    label: str


class SettingsLookups(Out):
    """The fixed lists a settings screen offers: an API key's scopes, from the list the key check enforces."""

    api_scopes: list[ScopeOption]


class ApiKeyCreated(Out):
    key: ApiKeyOut
    secret: str


AuditKind = Literal[
    "invited", "joined", "role_changed", "deleted", "created", "revoked", "login", "edited", "checked",
    "requested", "approved", "rejected", "returned", "withdrawn", "published",
]  # fmt: skip


class AuditEntryOut(Out):
    id: str
    team_id: str | None
    team: str | None = Field(description="The team's name; null for an entry outside any team, such as a sign-in")
    actor: str
    actor_name: str | None = Field(description="Null when the actor is not a person of this tenant")
    actor_email: str | None
    action: str
    kind: AuditKind = Field(description="The action as the console names it")
    summary: str = Field(description="One line a person reads")
    reason: str | None = Field(default=None, description="The reason recorded; null when the entry holds none")
    target_kind: str
    target_id: str
    target_name: str | None = Field(
        description="A member's email, an API key's name, or the name its service gave; null for other targets"
    )
    request_id: str
    at: str
    detail: dict[str, Any]


class AuditPage(ListResult[AuditEntryOut]):
    view_counts: dict[str, int] = Field(
        description=(
            "Entries in each of the audit page's views: all, changes (all but sign-ins), access, deletions, "
            "publishes, sign_ins"
        )
    )


Scope = Literal["all", "own"]


class RoleOut(Out):
    id: str
    name: str
    builtin: bool
    description: str
    permission_count: int
    assignment_count: int


class PermissionOut(Out):
    area: str
    action: str
    scope: Scope


class GridRow(Out):
    area: str
    # Every action in the catalogue: its scope when the role grants it, null when it does not.
    actions: dict[str, Scope | None]


class RoleDetail(RoleOut):
    permissions: list[PermissionOut]
    grid: list[GridRow]
    # Whether the caller may change this role's cells: a workspace admin, for any role but Admin.
    can_edit: bool = False
    # Why the caller may not change it, in words; None when they may.
    locked_reason: str | None = None
    # Cells this role may never hold, as area.action: a custom role's secrets, egress and Security-team ones.
    not_held: list[str] = Field(default_factory=list[str])


class RoleCreatedOut(RoleDetail):
    # Cells of the copied role a custom role may not hold (secrets, egress, Security team), left out of the copy.
    left_out: list[str] = Field(default_factory=list[str])


class RoleGrantIn(In):
    # Given in the team the request acts in (X-Team-Id), never one a body names.
    role_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class RoleHolderIn(In):
    """Who the role is given to, in the team the request acts in (X-Team-Id): a person by user id or a group."""

    kind: Literal["person", "group"]
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class RoleGrantOut(Out):
    id: str
    role_id: str
    role_name: str
    team_id: str
    expires_at: str | None = None
    granted_by: str
    created_at: str


class RoleHolderOut(Out):
    kind: Literal["person", "team", "group"]
    id: str
    team_id: str
    name: str
    email: str | None = None


class GrantingRole(Out):
    id: str
    name: str
    via: Literal["person", "team", "group"]


class EffectivePermission(Out):
    area: str
    action: str
    scope: Scope
    security_team_only: bool
    roles: list[GrantingRole]


class TeamPermissions(Out):
    team_id: str
    team_name: str
    permissions: list[EffectivePermission]
    # The Security-team cells the person's roles hold in this team's own grid: granted only where a route holds the
    # cell in the acting team (the agent instruction sections' settings.manage), never on a Security-only screen.
    held_in_team: list[EffectivePermission]


class RoleRef(Out):
    id: str
    name: str


class Holder(Out):
    id: str
    name: str
    email: str
    # The granting roles this person holds in the team.
    roles: list[str]
    # Granted in this team itself, not only by a grant in every team; listed first.
    in_team: bool = False


class HoldersOut(Out):
    team_id: str
    # Every role that grants the action, built-in first.
    roles: list[RoleRef]
    holders: list[Holder]


class AccessCheckIn(In):
    """The person by id, or by work email: a service deciding a request knows only the asker's address."""

    person_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_\-]{1,64}$")
    email: str | None = Field(default=None, min_length=3, max_length=320, pattern=EMAIL)
    area: str = Field(max_length=32)
    action: str = Field(max_length=16)
    # The record's owner or creator (email), for an `own` scope; the person who asked, for separation of duties.
    owner: str | None = Field(default=None, max_length=320)
    requested_by: str | None = Field(default=None, max_length=320)

    @model_validator(mode="after")
    def _one_person(self) -> AccessCheckIn:
        if (self.person_id is None) == (self.email is None):
            raise ValueError("give either personId or email")
        return self


class CheckRefusal(Out):
    code: str
    reason: str


class AccessCheckOut(Out):
    person_id: str
    team_id: str
    area: str
    action: str
    allowed: bool
    scope: Scope | None
    # The roles that grant it in the team (allowed), or the rule that refused it (a role, a policy, another team).
    granted_by: list[GrantingRole]
    refused_by: CheckRefusal | None


class WhyOut(AccessCheckOut):
    # The roles that grant the action in the team, and the people there who can give roles: who to ask.
    roles: list[RoleRef]
    askable: list[str]


class PermissionsOut(Out):
    person_id: str
    # The person's display name and address, so a person page names who it is about without a second list.
    name: str | None = None
    email: str | None = None
    permission_version: int
    # What the person may do in every team at once, from their `*` assignments (a workspace admin).
    workspace: list[EffectivePermission]
    teams: list[TeamPermissions]


# ── Sign-in methods, SSO and password reset ──

# A console path to return to: one leading slash, so it can never name another host.
NEXT_PATH = r"^/([^/\\\s][^\s]{0,498})?$"
DOMAIN = r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"


class OptionsIn(In):
    email: str = Field(min_length=3, max_length=320, pattern=EMAIL)


class SsoOption(Out):
    kind: Literal["oidc", "saml"]
    label: str


class OptionsOut(Out):
    password: bool
    sso: SsoOption | None


class SsoStartIn(In):
    """Either the person's work email, or a provider's address id (`/sso?provider=`, from an app-portal tile)."""

    email: str | None = Field(default=None, min_length=3, max_length=320, pattern=EMAIL)
    provider: str | None = Field(default=None, min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    next: str | None = Field(default=None, pattern=NEXT_PATH)
    # The invite link's token, when the person signs in from their invite: the sign-in may then link them.
    invite: str | None = Field(default=None, pattern=r"^inv_[A-Za-z0-9_-]{8,64}$")

    @model_validator(mode="after")
    def _one_of(self) -> SsoStartIn:
        if (self.email is None) == (self.provider is None):
            raise ValueError("give either email or provider")
        if self.invite is not None and self.email is None:
            raise ValueError("an invite signs in with its email")
        return self


class StepUpSsoStartIn(In):
    next: str | None = Field(default=None, pattern=NEXT_PATH)


class SsoStarted(Out):
    redirect_url: str
    flow_key: str


class SsoLink(Out):
    """A provider the signed-in person can sign in with, and whether their account there is linked."""

    provider_id: str
    kind: str
    label: str
    linked: bool
    linked_at: str | None


class SsoLinkStartIn(In):
    """The step-up token this session took in the last minutes (`/v1/auth/step-up` or its SSO form)."""

    step_up: str = Field(min_length=20, max_length=4000)
    next: str | None = Field(default=None, pattern=NEXT_PATH)


class SsoLinked(Out):
    """The provider the session's person can now sign in with."""

    provider_id: str
    kind: str


class SsoCompleteIn(In):
    code: str = Field(min_length=10, max_length=200)
    flow_key: str = Field(min_length=10, max_length=200)


class ForgotIn(In):
    email: str = Field(min_length=3, max_length=320, pattern=EMAIL)


class ResetIn(In):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(max_length=200)


class OidcSettings(In):
    issuer: str = Field(min_length=8, max_length=500, pattern=r"^https?://")
    client_id: str = Field(min_length=1, max_length=255)
    client_secret_ref: str | None = Field(default=None, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    scopes: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_:./-]{1,100}$")]] | None = Field(
        default=None, max_length=20
    )


class SamlSettings(In):
    idp_entity_id: str = Field(min_length=1, max_length=500)
    sso_url: str = Field(min_length=8, max_length=500, pattern=r"^https?://")
    # A certificate typed or uploaded, kept for a console that sends one; `certificates` takes several.
    certificate: str | None = Field(default=None, min_length=100, max_length=20000)
    certificates: list[Annotated[str, StringConstraints(min_length=100, max_length=20000)]] | None = Field(
        default=None, max_length=10
    )
    # The provider's metadata URL: its certificates are read from it on save and again every day.
    metadata_url: str | None = Field(default=None, max_length=1000, pattern=r"^https?://")
    email_attribute: str | None = Field(default=None, max_length=255)
    name_attribute: str | None = Field(default=None, max_length=255)
    # Sign each AuthnRequest, and refuse an assertion that is not encrypted; both need the SP key.
    sign_requests: bool = False
    require_encryption: bool = False
    # Whether an app-portal tile (a response nobody asked for) sends the person round a normal sign-in.
    tiles: bool = True


class JitSettings(In):
    """Where a person new to the workspace lands on their first sign-in through this provider: the team, or with no
    team the workspace's default team."""

    team: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    role: str = Field(max_length=16)


class GroupRule(In):
    group: str = Field(min_length=1, max_length=255)
    team: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    role: str = Field(max_length=16)


class GroupSettings(In):
    """Identity provider groups to team memberships: `source` is the OIDC claim or SAML attribute that lists
    the person's groups (default `groups`)."""

    source: str | None = Field(default=None, max_length=255)
    map: list[GroupRule] = Field(min_length=1, max_length=100)
    # When a person signs in without a group that gave them a membership: `remove` ends it (the default for a new
    # provider), `keep` leaves it. A missing or empty SAML groups attribute counts as no groups; only Entra's overage
    # claim (the list unknown) removes nothing.
    on_missing: Literal["keep", "remove"] | None = None


class ProviderIn(In):
    kind: Literal["password", "oidc", "saml"]
    label: Name
    enabled: bool = True
    domains: list[Annotated[str, StringConstraints(to_lower=True, max_length=253, pattern=DOMAIN)]] = Field(
        default_factory=list[str], max_length=50
    )
    oidc: OidcSettings | None = None
    saml: SamlSettings | None = None
    jit: JitSettings | None = None
    groups: GroupSettings | None = None


class OidcSettingsOut(Out):
    issuer: str
    client_id: str
    client_secret_ref: str | None
    scopes: list[str] | None


class CertificateOut(Out):
    fingerprint: str
    not_before: str
    not_after: str
    source: Literal["metadata", "upload", "manual"]
    added_at: str
    state: Literal["current", "expiring", "expired"]


class MetadataCertificateOut(Out):
    fingerprint: str
    not_before: str
    not_after: str


class MetadataIn(In):
    """An identity provider's metadata to read: its URL, or the file's contents."""

    url: str | None = Field(default=None, max_length=1000, pattern=r"^https?://")
    xml: str | None = Field(default=None, max_length=262144)

    @model_validator(mode="after")
    def _one_of(self) -> MetadataIn:
        if (self.url is None) == (self.xml is None):
            raise ValueError("give either url or xml")
        return self


class MetadataOut(Out):
    idp_entity_id: str
    sso_url: str
    certificates: list[MetadataCertificateOut]


class SamlSettingsOut(Out):
    idp_entity_id: str
    sso_url: str
    certificate: str | None
    certificates: list[CertificateOut]
    metadata_url: str | None
    metadata_read_at: str | None
    # What went wrong at the last metadata read; the certificates already trusted stay.
    metadata_error: str | None
    email_attribute: str | None
    name_attribute: str | None
    sign_requests: bool
    require_encryption: bool
    tiles: bool
    # What the identity provider is told about Ops AI: its entity id, consumer (reply) URL and metadata URL.
    sp_entity_id: str | None
    acs_url: str | None
    sp_metadata_url: str | None
    # The console address an app-portal tile opens; null for a provider saved before providers had their own address.
    sign_on_url: str | None


class JitOut(Out):
    team: str | None
    role: str


class GroupRuleOut(Out):
    group: str
    team: str
    role: str


class SignInTestStartOut(Out):
    redirect_url: str
    flow_id: str


class SignInTestOut(Out):
    # waiting until the provider answers; ok with what it sent; refused with the check that failed.
    state: Literal["waiting", "ok", "refused"]
    subject: str | None = None
    email: str | None = None
    name: str | None = None
    # None: the groups are unknown (Entra's overage claim, or no rules to read them), so group rules change nothing.
    groups: list[str] | None = None
    reason: str | None = None


class BreakGlassOut(Out):
    user_id: str
    email: str
    added_by: str
    added_at: str
    last_used_at: str | None


class GroupSettingsOut(Out):
    source: str | None
    map: list[GroupRuleOut]
    on_missing: Literal["keep", "remove"]


class TxtRecordOut(Out):
    name: str
    value: str


class DomainCheckOut(Out):
    """A listed domain: routes sign-in only once `verified_at` is set, after `record` was seen in its DNS."""

    domain: str
    verified_at: str | None
    record: TxtRecordOut


class ProviderOut(Out):
    id: str
    kind: Literal["password", "oidc", "saml"]
    label: str
    enabled: bool
    domains: list[str]
    verification: list[DomainCheckOut]
    oidc: OidcSettingsOut | None
    saml: SamlSettingsOut | None
    jit: JitOut | None
    groups: GroupSettingsOut | None


class PolicyIn(In):
    # A bool for a switch, a number from 0 to 1 or null for a floor, whole days or null for a retention; the catalogue
    # checks which the key takes. int before float, so whole days stay whole. A per-team key (publishReview) takes
    # the acting team's {area: mode}; a list policy (appWritesNeedApproval) takes the acting team's names; a choice
    # policy (egressNewHosts) takes one of its values.
    value: bool | int | float | str | dict[str, Any] | list[str] | None


class PolicyChoice(Out):
    value: str
    title: str
    description: str


class PolicyOut(Out):
    key: str
    # A per-team key's value is the whole {team: {area: mode}}.
    value: bool | int | float | str | dict[str, Any] | list[str] | None
    default: bool | int | float | str | dict[str, Any] | list[str] | None
    changed_by: str
    effect: str
    kind: Literal[
        "bool", "floor", "days", "hours", "publish_modes", "names", "choice", "app_changes", "app_changes_by_app",
        "by_area", "floor_rules", "record_id",
    ]  # fmt: skip
    title: str
    # The console page that draws it: "policies", "approvals" (the team's approval rules) or "risk" (Settings, AI
    # Risk; listed only while the area is on).
    shown_on: Literal["policies", "approvals", "risk"]
    # A "choice" policy's options, in order.
    choices: list[PolicyChoice] | None = None
    # A fact no value of the policy changes.
    note: str | None = None
    # What a switch means while it is on, shown only while On is chosen.
    on_note: str | None = None


class DevSignInIn(In):
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")


class DevTeamRole(Out):
    team: str
    role: str


class DevPerson(Out):
    """A seeded demo person the dev sign-in page offers; never the password."""

    name: str
    email: str
    teams: list[DevTeamRole]


class OAuthErrorOut(BaseModel):
    """An answer to an assistant's request in the shape OAuth clients read (RFC 6749 section 5.2)."""

    model_config = ConfigDict(extra="forbid")
    error: str
    error_description: str


class ConsentClient(Out):
    id: str
    name: str
    # The name is what the assistant called itself when it registered; nothing here checks it.
    name_is_self_reported: bool


class ConsentTeam(Out):
    id: str
    name: str


class ConsentOut(Out):
    client: ConsentClient
    # Where the browser goes back to after the answer, as the person should read it.
    redirect_host: str
    team: ConsentTeam
    resource: str
    connection_hours: int


class ConsentIn(In):
    client_id: str = Field(min_length=1, max_length=64)
    redirect_uri: str = Field(min_length=1, max_length=500)
    code_challenge: str = Field(min_length=1, max_length=200)
    code_challenge_method: str = Field(min_length=1, max_length=16)
    resource: str = Field(min_length=1, max_length=500)
    state: str | None = Field(default=None, max_length=500)
    decision: Literal["allow", "deny"]


class ConsentDecided(Out):
    redirect_to: str


class GrantOut(Out):
    id: str
    client_id: str
    client_name: str
    team_id: str
    team_name: str
    resource: str
    created_at: str
    expires_at: str
    last_used_at: str | None
