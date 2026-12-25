"""platform-service's tables, in its own migration chain (`alembic_version_platform`).

Every table carries `tenant_id` (the tenants table is keyed by it), and row-level security keeps each tenant's rows
from every other (migration 0001). An invited member is a `members` row with status `invited` and a hashed invite
token; it has no user until the invite is accepted. Secrets (API keys, refresh and invite tokens) are stored only as
SHA-256 hashes. Every reference to a team or user carries `tenant_id` too (migration 0002), because a foreign key is
checked without row-level security. Audit entries are append only: the tenant role may not update or delete them.
`team_id` is null for tenant-level events such as sign-in.

Roles are data (migration 0006): `roles` holds the seven built-in roles per tenant (five people are given, plus
Security admin and Owner, attached by rule) and any custom ones, `role_permissions` one row per (area, action) a role
grants with scope `all` or `own`, and `role_assignments` who holds which role in which team. An assignment's subject
is a person, a team or a group (`subject_kind`, `subject_id`; groups and their people are `groups` and
`group_members`, migration 0046), and its `team_id` is the team it applies in or `*` for every team; both are never
null so the unique index dedupes on every database. `tenants.permission_version` rises with every change to any of
these or to a membership, and the platform token carries it so services can cache what a person may do.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine.default import DefaultExecutionContext

from ops_access import OWNER
from ops_store.listing import LISTED
from ops_store.outbox import outbox_table
from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, system

metadata = sa.MetaData()


def _name_key(context: DefaultExecutionContext) -> str:
    """An insert that names a team and no key gets the lower-case name (seeds and tests write teams directly)."""
    return str(context.get_current_parameters()["name"]).lower()


tenants = sa.Table(
    "tenants",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("name", sa.String(200), nullable=False),
    # active | suspended | closed (its owner deleted it, restorable for the window) | purging | purged
    sa.Column("status", sa.String(16), nullable=False),
    # Email domains an invite may be accepted from; empty means any.
    sa.Column("allowed_domains", sa.JSON, nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("permission_version", sa.Integer, nullable=False, server_default="1"),
    # Migration 0014: the workspace's security team (null: none, so nobody holds its actions; 0029 wrote the
    # install default into each workspace that had it) and the team new people join when nothing else names one.
    sa.Column("security_team_id", sa.String(64)),
    sa.Column("default_team_id", sa.String(64)),
    # Migration 0026: when and by whom the workspace was closed; a restore clears both.
    sa.Column("closed_at", sa.String(40)),
    sa.Column("closed_by", sa.String(64)),
    # Migration 20261128_1200: an id starting with `_` names one of the install's own scopes (ops_service_kit.tenancy),
    # so no account takes one.
    sa.CheckConstraint("SUBSTRING(id, 1, 1) <> '_'", name="ck_tenants_id_not_reserved"),
    info=TENANT_SCOPED,
)

teams = sa.Table(
    "teams",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("owner_groups", sa.JSON, nullable=False),
    sa.Column("scope", sa.String(16), nullable=False),  # all | owned
    sa.Column("created_at", sa.String(40), nullable=False),
    # Migration 0013: an archived team keeps what it owns and leaves its members' tokens.
    # active | archived | deleted (never removed as a row, since audit entries reference it)
    sa.Column("status", sa.String(16), nullable=False, server_default="active"),
    sa.Column("archived_at", sa.String(40)),
    # The lower-case name: two teams of one workspace never share a name in any case, on every database.
    # The members list sorts by it (`sortBy=teamId`); uq_teams_tenant_name leads with it after the tenant.
    sa.Column("name_key", sa.String(200), nullable=False, default=_name_key, info=LISTED),
    sa.Column("template_id", sa.String(64)),  # the provisioning template's id for a team it made
    sa.Column("protection", sa.String(16), nullable=False, server_default="none"),  # none | managed | system
    sa.UniqueConstraint("tenant_id", "id", name="uq_teams_tenant_id"),
    sa.UniqueConstraint("tenant_id", "name_key", name="uq_teams_tenant_name"),
    info=TENANT_SCOPED,
)

users = sa.Table(
    "users",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    sa.Column("email", sa.String(320), nullable=False),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),  # active | suspended
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.UniqueConstraint("tenant_id", "email", name="uq_users_tenant_email"),
    sa.UniqueConstraint("tenant_id", "id", name="uq_users_tenant_id"),
    info=TENANT_SCOPED,
)

# Tenant-scoped, not team-owned: a membership is the account's record of who is in which team ("The tenant holds
# people, not work", docs/architecture/identity-and-tenancy.md), read across teams by the account's access pages
# (TENANT_HELD in scripts/tests/test_team_boundary.py, which fails on a team column that is neither).
members = sa.Table(
    "members",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    sa.Column("team_id", sa.String(64), nullable=False, index=True),
    sa.Column("user_id", sa.String(64)),  # null while invited
    sa.Column("email", sa.String(320), nullable=False),
    sa.Column("role", sa.String(16), nullable=False, info=LISTED),  # a key of ops_access MEMBER_ROLE_TO_BUILTIN
    sa.Column("status", sa.String(16), nullable=False, info=LISTED),  # active | invited | removed
    sa.Column("invite_token_hash", sa.String(64), unique=True),
    sa.Column("invite_expires_at", sa.String(40)),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("updated_at", sa.String(40), nullable=False),
    sa.UniqueConstraint("team_id", "email", name="uq_members_team_email"),
    # The members list filters a team's people by role and by status.
    sa.Index("ix_members_team_role", "team_id", "role"),
    sa.Index("ix_members_team_status", "team_id", "status"),
    sa.ForeignKeyConstraint(["tenant_id", "team_id"], ["teams.tenant_id", "teams.id"], name="fk_members_team"),
    sa.ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"], name="fk_members_user"),
    info=TENANT_SCOPED,
)

api_keys = sa.Table(
    "api_keys",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    sa.Column("team_id", sa.String(64), nullable=False, index=True),
    sa.Column("name", sa.String(200), nullable=False, info=LISTED),
    sa.Column("prefix", sa.String(64), nullable=False, unique=True),  # the key's id, looked up before the hash
    sa.Column("secret_hash", sa.String(64), nullable=False),
    sa.Column("scopes", sa.JSON, nullable=False),  # read | write
    sa.Column("created_by", sa.String(64), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False, info=LISTED),
    sa.Column("last_used_at", sa.String(40), info=LISTED),
    sa.Column("revoked_at", sa.String(40)),
    # Set when the creator leaves the team or is suspended (I10); a disabled key verifies as revoked.
    sa.Column("disabled_at", sa.String(40)),
    sa.Column("expires_at", sa.String(40), info=LISTED),  # null: the key does not expire
    # What the key may start: agent or workflow, its id, and a pinned workflow version (null: the live one). No
    # target: any live workflow of the key's team.
    sa.Column("target_kind", sa.String(16), info=LISTED),
    sa.Column("target_id", sa.String(64), info=LISTED),
    sa.Column("target_version", sa.Integer),
    # Raised by every write (store/key_events.py), so a copy of the key keeps its newest state in any delivery order.
    sa.Column("revision", sa.Integer, nullable=False, server_default=sa.text("1")),
    sa.ForeignKeyConstraint(["tenant_id", "team_id"], ["teams.tenant_id", "teams.id"], name="fk_api_keys_team"),
    sa.ForeignKeyConstraint(["tenant_id", "created_by"], ["users.tenant_id", "users.id"], name="fk_api_keys_creator"),
    # The keys list keeps the keys made for one target (an MCP link's Keys tab).
    sa.Index("ix_api_keys_team_target_kind", "team_id", "target_kind"),
    sa.Index("ix_api_keys_team_target_id", "team_id", "target_id"),
    # The keys list sorts by name, creation, last use and expiry.
    sa.Index("ix_api_keys_team_name", "team_id", "name"),
    sa.Index("ix_api_keys_team_created_at", "team_id", "created_at"),
    sa.Index("ix_api_keys_team_last_used_at", "team_id", "last_used_at"),
    sa.Index("ix_api_keys_team_expires_at", "team_id", "expires_at"),
    info=TENANT_SCOPED,
)

sessions = sa.Table(
    "sessions",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    sa.Column("user_id", sa.String(64), nullable=False, index=True),
    sa.Column("auth_method", sa.String(16), nullable=False),  # dev | invite | password | oidc | saml
    # The sign-in provider the session started with (migration 0010); an SSO step-up goes back to it. Null: password.
    sa.Column("provider_id", sa.String(64)),
    # Rotated on every refresh, and a grace renewal replaces it too. The one replaced stays accepted for the refresh
    # grace window, measured from `rotated_at` (a console renewal's reply can be lost to a page that unloads), and
    # revokes the session when presented after it; any other earlier one matches nothing and is refused alone. No
    # unique index on the previous hash: SQL Server allows one NULL in a unique index.
    sa.Column("refresh_hash", sa.String(64), nullable=False, unique=True),
    sa.Column("prev_refresh_hash", sa.String(64)),
    sa.Column("rotated_at", sa.String(40)),
    sa.Column("expires_at", sa.String(40), nullable=False),
    sa.Column("revoked_at", sa.String(40)),
    sa.Column("last_seen_at", sa.String(40), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    # Migration 0034: `console` for a sign-in, `mcp` for an assistant a person allowed at a team's MCP address. A grant
    # also holds the client, the one team and the address it was allowed for, and the authorization code it was
    # opened with (stored hashed, bound to the redirect and the PKCE challenge, used once).
    sa.Column("kind", sa.String(8), nullable=False, server_default="console"),
    sa.Column("client_id", sa.String(64)),
    sa.Column("team_id", sa.String(64)),
    sa.Column("resource", sa.String(500)),
    sa.Column("code_hash", sa.String(64)),
    sa.Column("code_challenge", sa.String(64)),
    sa.Column("redirect_uri", sa.String(500)),
    sa.Column("code_expires_at", sa.String(40)),
    sa.Column("code_used_at", sa.String(40)),
    sa.ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"], name="fk_sessions_user"),
    info=TENANT_SCOPED,
)

audit_entries = sa.Table(
    "audit_entries",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    sa.Column("team_id", sa.String(64), index=True),
    sa.Column("actor", sa.String(320), nullable=False),
    sa.Column("action", sa.String(80), nullable=False),
    sa.Column("target_kind", sa.String(40), nullable=False),
    sa.Column("target_id", sa.String(64), nullable=False),
    sa.Column("request_id", sa.String(64), nullable=False),
    sa.Column("at", sa.String(40), nullable=False, info=LISTED),
    sa.Column("detail", sa.JSON(none_as_null=True), nullable=False),
    sa.ForeignKeyConstraint(["tenant_id", "team_id"], ["teams.tenant_id", "teams.id"], name="fk_audit_entries_team"),
    # The audit list is newest first and sorts by time.
    sa.Index("ix_audit_entries_at", "tenant_id", "at"),
    # A record's evidence file reads every entry about it without scanning the tenant's log.
    sa.Index("ix_audit_entries_target", "tenant_id", "target_kind", "target_id", "at"),
    info=TENANT_SCOPED,
)

roles = sa.Table(
    "roles",
    metadata,
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), primary_key=True),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("name", sa.String(200), nullable=False, info=LISTED),
    sa.Column("builtin", sa.Boolean, nullable=False, info=LISTED),
    sa.Column("description", sa.String(500), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    # The roles list filters on built-in or custom (`builtin`).
    sa.Index("ix_roles_builtin", "tenant_id", "builtin"),
    # The roles list, and a person's own grants, sort by the role's name.
    sa.Index("ix_roles_name", "tenant_id", "name"),
    info=TENANT_SCOPED,
)

role_permissions = sa.Table(
    "role_permissions",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("role_id", sa.String(64), primary_key=True),
    sa.Column("area", sa.String(32), primary_key=True),
    sa.Column("action", sa.String(16), primary_key=True),
    sa.Column("scope", sa.String(8), nullable=False),  # all | own
    sa.ForeignKeyConstraint(["tenant_id", "role_id"], ["roles.tenant_id", "roles.id"], name="fk_role_permissions_role"),
    info=TENANT_SCOPED,
)

role_assignments = sa.Table(
    "role_assignments",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False),
    sa.Column("subject_kind", sa.String(8), nullable=False),  # person | team | group
    sa.Column("subject_id", sa.String(64), nullable=False),  # a user id, a team id or a group id
    sa.Column("role_id", sa.String(64), nullable=False),
    sa.Column("team_id", sa.String(64), nullable=False),  # the team it applies in, or * for every team
    sa.Column("expires_at", sa.String(40)),  # null: no expiry
    sa.Column("granted_by", sa.String(320), nullable=False),
    sa.Column("reason", sa.String(500), nullable=False),
    # membership: kept equal to members.role by the member routes; grant: given on its own.
    sa.Column("source", sa.String(16), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    # One assignment per subject, role and team: a repeat grant extends or replaces it, never stacks.
    sa.UniqueConstraint("tenant_id", "subject_kind", "subject_id", "role_id", "team_id", name="uq_role_assignments"),
    sa.Index("ix_role_assignments_subject", "tenant_id", "subject_id"),
    # Who holds a role: a role's holders, a team's admins, and the foreign key to roles.
    sa.Index("ix_role_assignments_role", "tenant_id", "role_id"),
    sa.ForeignKeyConstraint(["tenant_id", "role_id"], ["roles.tenant_id", "roles.id"], name="fk_role_assignments_role"),
    info=TENANT_SCOPED,
)
# One owner per workspace: two transfers racing cannot both leave an Owner assignment behind.
sa.Index(
    "ux_role_assignments_owner",
    role_assignments.c.tenant_id,
    unique=True,
    postgresql_where=role_assignments.c.role_id == OWNER.id,
    mssql_where=role_assignments.c.role_id == OWNER.id,
    sqlite_where=role_assignments.c.role_id == OWNER.id,
)

# Sign-in (migration 0010). A workspace with no enabled provider signs in by password; once one is enabled,
# the enabled rows are its methods. A domain row sends an email domain to one SSO provider; a domain is unique
# across tenants, so one address never has two workspaces to sign in to. An identity links a provider's subject to a
# person, unique per provider, so a first sign-in that races itself links one person. A flow is one round trip to an
# identity provider: its state and its handoff code are stored hashed and used once; the PKCE verifier is kept as is
# because the code exchange needs it, and it lives ten minutes. Password credentials and reset tokens are stored as
# hashes only.
groups = sa.Table(
    "groups",
    metadata,
    # A set of people a role is given to (migration 0046). A group a sign-in provider keeps names the provider and the
    # exact value it sends (`external_value`); one kept by hand names neither. A group's assignment never carries a
    # privileged cell (`ops_access.PRIVILEGED`): the store refuses one and `holdings_with` leaves one out.
    # The key is named so SQL Server keeps one name across a down and up (it names an unnamed one at random).
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id", name="groups_tenant_id_fkey"), primary_key=True),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("provider_id", sa.String(64)),
    sa.Column("external_value", sa.String(255)),
    sa.Column("created_by", sa.String(320), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    # A group is picked by name, as a role is.
    sa.UniqueConstraint("tenant_id", "name", name="uq_groups_name"),
    info=TENANT_SCOPED,
)
group_members = sa.Table(
    "group_members",
    metadata,
    # Who is in a group: `source` is `manual` (an admin added them) or `provider` (their last sign-in said so), so a
    # sign-in removes only the people it added.
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("group_id", sa.String(64), primary_key=True),
    sa.Column("user_id", sa.String(64), primary_key=True),
    sa.Column("source", sa.String(16), nullable=False),
    sa.Column("added_by", sa.String(320), nullable=False),
    sa.Column("added_at", sa.String(40), nullable=False),
    # A person's groups, read on every token issue (`holdings_with`).
    sa.Index("ix_group_members_user", "tenant_id", "user_id"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "group_id"], ["groups.tenant_id", "groups.id"], name="fk_group_members_group", ondelete="CASCADE"
    ),
    sa.ForeignKeyConstraint(
        ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], name="fk_group_members_user", ondelete="CASCADE"
    ),
    info=TENANT_SCOPED,
)
signin_providers = sa.Table(
    "signin_providers",
    metadata,
    # Ids are chosen by the workspace's admin, so they are unique per tenant: another tenant's id never collides.
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), primary_key=True),
    sa.Column("kind", sa.String(16), nullable=False),  # password | oidc | saml
    sa.Column("label", sa.String(200), nullable=False),
    sa.Column("enabled", sa.Boolean, nullable=False),
    # Non-secret settings; a client secret is named here (clientSecretRef) and kept sealed in signin_secrets.
    sa.Column("config", sa.JSON, nullable=False),
    # A person new to the workspace joins this team with this role on their first sign-in; null team: no new people.
    sa.Column("jit_team_id", sa.String(64)),
    sa.Column("jit_role", sa.String(16)),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("updated_at", sa.String(40), nullable=False),
    # Random, set at creation: names the provider in its own SAML addresses across workspaces (migration 0034).
    sa.Column("sp_id", sa.String(40)),
    sa.ForeignKeyConstraint(["tenant_id", "jit_team_id"], ["teams.tenant_id", "teams.id"], name="fk_signin_jit_team"),
    sa.Index("ux_signin_providers_sp_id", "sp_id", unique=True),
    info=TENANT_SCOPED,
)

# Migration 0030: the secrets a workspace's sign-in providers name (an OIDC client secret), sealed under the
# install's secrets key with the tenant and name as context; a value is never read back through the API.
signin_secrets = sa.Table(
    "signin_secrets",
    metadata,
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), primary_key=True),
    sa.Column("name", sa.String(100), primary_key=True),
    sa.Column("ciphertext", sa.Text, nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("created_by", sa.String(64), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("rotated_at", sa.String(40)),
    info=TENANT_SCOPED,
)

signin_domains = sa.Table(
    "signin_domains",
    metadata,
    sa.Column("domain", sa.String(253), primary_key=True),  # lower-case
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), primary_key=True, index=True),
    sa.Column("provider_id", sa.String(64), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    # The value the workspace publishes as `ops-ai-verify=<token>` in the domain's TXT records.
    sa.Column("token", sa.String(64), nullable=False),
    # Set when the record was seen; only then does the domain route sign-in.
    sa.Column("verified_at", sa.String(40)),
    sa.ForeignKeyConstraint(
        ["tenant_id", "provider_id"],
        ["signin_providers.tenant_id", "signin_providers.id"],
        name="fk_signin_domains_provider",
        ondelete="CASCADE",
    ),
    info=TENANT_SCOPED,
)
signin_certificates = sa.Table(
    "signin_certificates",
    metadata,
    # A provider's trusted signing certificates (migration 0034). Keyed by fingerprint within the provider, since two
    # workspaces may trust one identity provider's certificate.
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("provider_id", sa.String(64), primary_key=True),
    sa.Column("fingerprint", sa.String(64), primary_key=True),
    sa.Column("pem", sa.Text, nullable=False),
    sa.Column("not_before", sa.String(40), nullable=False),
    sa.Column("not_after", sa.String(40), nullable=False),
    sa.Column("source", sa.String(16), nullable=False),  # metadata | upload | manual
    sa.Column("added_at", sa.String(40), nullable=False),
    sa.Column("added_by", sa.String(64), nullable=False),
    # Set when an admin removes it or a save no longer lists it; a removed certificate is never trusted.
    sa.Column("removed_at", sa.String(40)),
    # The last expiry notice sent: "30", "7" or "expired".
    sa.Column("warned", sa.String(16)),
    sa.ForeignKeyConstraint(
        ["tenant_id", "provider_id"],
        ["signin_providers.tenant_id", "signin_providers.id"],
        name="fk_signin_certificates_provider",
        ondelete="CASCADE",
    ),
    sa.Index("ix_signin_certificates_not_after", "not_after"),
    info=TENANT_SCOPED,
)
signin_group_rules = sa.Table(
    "signin_group_rules",
    metadata,
    # A provider's group mapping (migration 0034): the person in `group_value` (the exact value the provider sends)
    # gets `role` in `team_id`. Never admin: the service refuses it on save (decision D5).
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
    sa.Column("provider_id", sa.String(64), nullable=False),
    sa.Column("group_value", sa.String(255), nullable=False),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("role", sa.String(16), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("created_by", sa.String(64), nullable=False),
    sa.UniqueConstraint("provider_id", "group_value", "team_id", name="uq_signin_group_rules"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "provider_id"],
        ["signin_providers.tenant_id", "signin_providers.id"],
        name="fk_signin_group_rules_provider",
        ondelete="CASCADE",
    ),
    sa.ForeignKeyConstraint(
        ["tenant_id", "team_id"], ["teams.tenant_id", "teams.id"], name="fk_signin_group_rules_team"
    ),
    info=TENANT_SCOPED,
)
signin_grants = sa.Table(
    "signin_grants",
    metadata,
    # Where a membership came from: a provider's first sign-in (`jit`) or one of its group rules (`group`, one row
    # per rule that gives it). Group removal ends only a membership with a `group` row and no matching rule left, so a
    # membership given by hand, which has no row here, is never removed by a sign-in.
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
    sa.Column("member_id", sa.String(64), sa.ForeignKey("members.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("provider_id", sa.String(64), nullable=False),
    # Null for a first-sign-in grant, for a group grant whose rule was deleted, and for one read back from the audit log
    # that no single rule explains; a group grant with no rule still counts as given by groups.
    sa.Column("rule_id", sa.String(64), sa.ForeignKey("signin_group_rules.id", ondelete="SET NULL")),
    sa.Column("why", sa.String(8), nullable=False),  # jit | group
    sa.Column("granted_at", sa.String(40), nullable=False),
    sa.ForeignKeyConstraint(
        ["tenant_id", "provider_id"],
        ["signin_providers.tenant_id", "signin_providers.id"],
        name="fk_signin_grants_provider",
        ondelete="CASCADE",
    ),
    info=TENANT_SCOPED,
)
signin_break_glass = sa.Table(
    "signin_break_glass",
    metadata,
    # The Security admins who may sign in by password while company sign-in is required (migration 0034, decision D7).
    # A person who no longer holds settings.manage in the Security team is not counted, whatever this table holds.
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("user_id", sa.String(64), primary_key=True),
    sa.Column("added_by", sa.String(64), nullable=False),
    sa.Column("added_at", sa.String(40), nullable=False),
    sa.Column("last_used_at", sa.String(40)),
    sa.ForeignKeyConstraint(
        ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], name="fk_signin_break_glass_user", ondelete="CASCADE"
    ),
    info=TENANT_SCOPED,
)
# One verified owner per domain, so a domain's people go to one workspace's provider; a pending claim blocks nobody.
sa.Index(
    "ux_signin_domains_verified",
    signin_domains.c.domain,
    unique=True,
    postgresql_where=signin_domains.c.verified_at.isnot(None),
    mssql_where=signin_domains.c.verified_at.isnot(None),
    sqlite_where=signin_domains.c.verified_at.isnot(None),
)

signin_identities = sa.Table(
    "signin_identities",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    sa.Column("provider_id", sa.String(64), nullable=False),
    sa.Column("subject", sa.String(255), nullable=False),
    sa.Column("user_id", sa.String(64), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("last_used_at", sa.String(40), nullable=False),
    # One person per provider subject: two first sign-ins racing each other link one person.
    sa.UniqueConstraint("tenant_id", "provider_id", "subject", name="uq_signin_identities_subject"),
    # One provider subject per person: a second account at the provider never becomes another way into the person.
    sa.UniqueConstraint("tenant_id", "provider_id", "user_id", name="uq_signin_identities_person"),
    sa.ForeignKeyConstraint(
        ["tenant_id", "provider_id"],
        ["signin_providers.tenant_id", "signin_providers.id"],
        name="fk_signin_identities_provider",
        ondelete="CASCADE",
    ),
    sa.ForeignKeyConstraint(
        ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], name="fk_signin_identities_user"
    ),
    info=TENANT_SCOPED,
)

signin_flows = sa.Table(
    "signin_flows",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    sa.Column("provider_id", sa.String(64), nullable=False),
    sa.Column("purpose", sa.String(16), nullable=False),  # sign_in | step_up | test | link
    sa.Column("state_hash", sa.String(64), nullable=False, unique=True),
    # The hash of the key the starting browser holds; completing the flow needs it.
    sa.Column("browser_hash", sa.String(64), nullable=False),
    sa.Column("verifier", sa.String(128)),  # OIDC PKCE
    sa.Column("nonce", sa.String(128)),  # OIDC
    sa.Column("request_id", sa.String(64)),  # SAML AuthnRequest ID
    sa.Column("next_path", sa.String(500)),
    sa.Column("session_id", sa.String(64)),  # step-up: the session it confirms
    sa.Column("user_id", sa.String(64)),  # set when the provider answered
    sa.Column("handoff_hash", sa.String(64), unique=True),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("expires_at", sa.String(40), nullable=False),
    sa.Column("answered_at", sa.String(40)),
    sa.Column("used_at", sa.String(40)),
    # A test sign-in's result (0033): state, subject, email, name, groups, or the check that failed. Read only by the
    # admin who started it (`user_id`); a test flow never gets a handoff, so it can never become a session.
    sa.Column("test_result", sa.JSON(none_as_null=True)),
    # A link flow's provider subject, kept from the provider's answer until the session that started it completes.
    sa.Column("subject", sa.String(255)),
    # The hash of the invite a sign-in was started from; the answer may then link the invited person.
    sa.Column("invite_hash", sa.String(64)),
    sa.ForeignKeyConstraint(
        ["tenant_id", "provider_id"],
        ["signin_providers.tenant_id", "signin_providers.id"],
        name="fk_signin_flows_provider",
        ondelete="CASCADE",
    ),
    info=TENANT_SCOPED,
)

password_credentials = sa.Table(
    "password_credentials",
    metadata,
    sa.Column("user_id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    sa.Column("hash", sa.String(255), nullable=False),
    sa.Column("updated_at", sa.String(40), nullable=False),
    sa.ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"], name="fk_password_user"),
    info=TENANT_SCOPED,
)

password_resets = sa.Table(
    "password_resets",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), nullable=False, index=True),
    sa.Column("user_id", sa.String(64), nullable=False),
    sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("expires_at", sa.String(40), nullable=False),
    sa.Column("used_at", sa.String(40)),
    sa.ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"], name="fk_password_resets_user"),
    info=TENANT_SCOPED,
)

# Wrong passwords per person in the current window, and until when sign-in and step-up refuse them.
signin_lockouts = sa.Table(
    "signin_lockouts",
    metadata,
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), primary_key=True),
    sa.Column("user_id", sa.String(64), primary_key=True),
    sa.Column("failures", sa.Integer, nullable=False),
    sa.Column("first_failed_at", sa.String(40), nullable=False),
    sa.Column("locked_until", sa.String(40)),
    sa.ForeignKeyConstraint(["tenant_id", "user_id"], ["users.tenant_id", "users.id"], name="fk_signin_lockouts_user"),
    info=TENANT_SCOPED,
)

# Wrong passwords at sign-in per email address, known or not: the address as a SHA-256 of its lowercased form,
# with no tenant, since sign-in names none. An address that matches nobody locks exactly as a known one does.
signin_email_failures = sa.Table(
    "signin_email_failures",
    metadata,
    sa.Column("email_hash", sa.String(64), primary_key=True),
    sa.Column("failures", sa.Integer, nullable=False),
    sa.Column("first_failed_at", sa.String(40), nullable=False),
    sa.Column("locked_until", sa.String(40)),
    info=system("sign-in names no workspace, so wrong passwords are counted per address for the whole install"),
)

# Assistants that registered themselves at /oauth/register (migration 0035). Registration happens before anyone signs
# in, so a client belongs to the install and holds no tenant until a person first allows it (`tenant_id`,
# `consented_at`); one never consented to is deleted after 24 hours by the next registration.
oauth_clients = sa.Table(
    "oauth_clients",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("name", sa.String(100), nullable=False),
    sa.Column("redirect_uris", sa.JSON, nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("consented_at", sa.String(40)),
    sa.Column("tenant_id", sa.String(64)),
    info=system("an assistant registers before anyone signs in, so a client has no tenant until a person allows it"),
)

# Assistant registrations and sign-in starts per caller address in the current one-minute window (migration 0036),
# `kind` naming which; no tenant, since nobody is signed in yet.
oauth_address_counts = sa.Table(
    "oauth_address_counts",
    metadata,
    sa.Column("kind", sa.String(16), primary_key=True),
    sa.Column("address", sa.String(64), primary_key=True),
    sa.Column("hits", sa.Integer, nullable=False),
    sa.Column("window_start", sa.String(40), nullable=False),
    info=system("counts callers by address before anyone signs in, so no row names a tenant"),
)

# The stricter rules an admin has switched on: one row per policy a tenant has set, the value as JSON; a policy
# with no row has its open default from ops_access.POLICIES. A change bumps `tenants.permission_version`, since tokens
# carry the values, and is recorded in audit_entries with its before and after.
policies = sa.Table(
    "policies",
    metadata,
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), primary_key=True),
    sa.Column("key", sa.String(64), primary_key=True),
    sa.Column("value", sa.JSON(none_as_null=False), nullable=False),
    sa.Column("updated_by", sa.String(320), nullable=False),
    sa.Column("updated_at", sa.String(40), nullable=False),
    info=TENANT_SCOPED,
)

# One AI Risk project per row (migration 20261213_2000), owned by a team: every read carries `team_visible`, and the
# store enters the acting team's scope (`team_tx`). The agent or workflow it stands for is kept by id only; its base
# is the knowledge base made for its documents in kb-service. `name_key` is the name lowercased, so a name is unique
# in its team in any case, as kb-service compares base names.
risk_projects = sa.Table(
    "risk_projects",
    metadata,
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), primary_key=True),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("name", sa.String(120), nullable=False),
    sa.Column("name_key", sa.String(120), nullable=False, info=LISTED),
    sa.Column("kind", sa.String(24), info=LISTED),  # None: Other
    sa.Column("subject_kind", sa.String(16)),
    sa.Column("subject_id", sa.String(64)),
    sa.Column("business_line", sa.String(80)),
    sa.Column("owner_user_id", sa.String(64), nullable=False),
    sa.Column("uses_ai", sa.Boolean, nullable=False),
    sa.Column("status", sa.String(24), nullable=False),
    sa.Column("residual", sa.String(8), info=LISTED),  # None: not rated
    # The AI inventory's fields for a system, all optional: who makes it, which of their models or products, and
    # which version is in use. None on every project saved before them.
    sa.Column("provider", sa.String(80), info=LISTED),
    sa.Column("model", sa.String(120)),
    sa.Column("version", sa.String(40)),
    # Where `residual` came from: `assessment` (the latest intake's level) or `manual` (set by a team admin, with the
    # reason). None on a project rated at create or not rated.
    sa.Column("level_source", sa.String(16)),
    sa.Column("level_reason", sa.String(500)),
    # When the newest sign-off was asked for and when the project was approved, for the sign-off time on the
    # Portfolio (migration 20261222_0100); None until each happens.
    sa.Column("sign_off_requested_at", sa.String(40)),
    sa.Column("approved_at", sa.String(40)),
    sa.Column("kb_id", sa.String(64), nullable=False),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("created_by", sa.String(64), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("updated_at", sa.String(40), nullable=False),
    sa.ForeignKeyConstraint(
        ["tenant_id", "team_id"], ["teams.tenant_id", "teams.id"], name="fk_risk_projects_team", ondelete="CASCADE"
    ),
    sa.UniqueConstraint("tenant_id", "team_id", "name_key", name="uq_risk_projects_name"),
    sa.UniqueConstraint("tenant_id", "kb_id", name="uq_risk_projects_kb"),
    sa.Index("ix_risk_projects_team", "tenant_id", "team_id", "residual"),
    sa.Index("ix_risk_projects_kind", "tenant_id", "team_id", "kind"),
    sa.Index("ix_risk_projects_provider", "tenant_id", "team_id", "provider"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)
# One project per agent or workflow in a team; filtered, since SQL Server lets a unique index hold one null row only.
# Both columns, as the SQL Server compiler filters every nullable column of a unique index.
_SUBJECT_SET = sa.and_(risk_projects.c.subject_id.isnot(None), risk_projects.c.subject_kind.isnot(None))
sa.Index(
    "ux_risk_projects_subject",
    risk_projects.c.tenant_id,
    risk_projects.c.team_id,
    risk_projects.c.subject_kind,
    risk_projects.c.subject_id,
    unique=True,
    postgresql_where=_SUBJECT_SET,
    mssql_where=_SUBJECT_SET,
    sqlite_where=_SUBJECT_SET,
)

# Each intake submitted for a risk project (migration 20261215_0300), newest last; a submit also sets the project's
# `residual`. Owned by the project's team like the project. It leaves with its project (cascade) and carries no foreign
# key to teams, since SQL Server refuses a second cascade path from teams. `reviews` holds the reviews the answers
# added, each waiting until the review queue takes them.
risk_assessments = sa.Table(
    "risk_assessments",
    metadata,
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), primary_key=True),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("project_id", sa.String(64), nullable=False),
    sa.Column("answers", sa.JSON(none_as_null=False), nullable=False),
    sa.Column("points", sa.Integer, nullable=False),
    sa.Column("level", sa.String(8), nullable=False),
    sa.Column("reviews", sa.JSON(none_as_null=False), nullable=False),
    sa.Column("created_by", sa.String(64), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    # When the start-up hand-over saw this intake (ops_platform.store.risk_handover); empty until then, so a restart
    # reads only intakes no start has seen.
    sa.Column("handed_over_at", sa.String(40)),
    sa.ForeignKeyConstraint(
        ["tenant_id", "project_id"],
        ["risk_projects.tenant_id", "risk_projects.id"],
        name="fk_risk_assessments_project",
        ondelete="CASCADE",
    ),
    sa.Index("ix_risk_assessments_project", "tenant_id", "project_id", "created_at"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

# A project's risk register (migration 20261222_0100). Scores and bands are worked out by the server from likelihood
# and impact, never taken from the client. A risk accepted from a draft carries the draft item's id, unique per team, so
# a retried accept adds one entry. Like assessments, it leaves with its project and has no foreign key to teams.
risk_entries = sa.Table(
    "risk_entries",
    metadata,
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), primary_key=True),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("project_id", sa.String(64), nullable=False, info=LISTED),
    sa.Column("title", sa.String(200), nullable=False, info=LISTED),
    sa.Column("category", sa.String(80), nullable=False, info=LISTED),
    sa.Column("likelihood", sa.Integer, nullable=False),
    sa.Column("impact", sa.Integer, nullable=False),
    sa.Column("residual_likelihood", sa.Integer),
    sa.Column("residual_impact", sa.Integer),
    sa.Column("inherent_score", sa.Integer, nullable=False),
    sa.Column("residual_score", sa.Integer),
    sa.Column("owner_user_id", sa.String(64), info=LISTED),
    sa.Column("mitigation", sa.String(2000)),
    sa.Column("due_on", sa.String(10), info=LISTED),
    sa.Column("status", sa.String(16), nullable=False, info=LISTED),  # open | closed
    sa.Column("cause", sa.String(1000)),
    sa.Column("consequence", sa.String(1000)),
    sa.Column("origin", sa.String(16), nullable=False, info=LISTED),
    sa.Column("draft_item_id", sa.String(64)),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("created_by", sa.String(64), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.Column("updated_at", sa.String(40), nullable=False),
    sa.Column("closed_at", sa.String(40)),
    sa.Column("closed_by", sa.String(64)),
    sa.ForeignKeyConstraint(
        ["tenant_id", "project_id"],
        ["risk_projects.tenant_id", "risk_projects.id"],
        name="fk_risk_entries_project",
        ondelete="CASCADE",
    ),
    sa.Index("ix_risk_entries_project", "tenant_id", "team_id", "project_id", "status", "created_at"),
    sa.Index("ix_risk_entries_category", "tenant_id", "team_id", "status", "category"),
    # One per column the team register filters or sorts on (20261223_1600_risk_list_index).
    *(
        sa.Index(f"ix_risk_entries_list_{c}", "tenant_id", "team_id", c)
        for c in ("title", "category", "due_on", "origin", "owner_user_id")
    ),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)
_DRAFTED = risk_entries.c.draft_item_id.isnot(None)
sa.Index(
    "ux_risk_entries_draft_item",
    risk_entries.c.tenant_id,
    risk_entries.c.team_id,
    risk_entries.c.draft_item_id,
    unique=True,
    postgresql_where=_DRAFTED,
    mssql_where=_DRAFTED,
    sqlite_where=_DRAFTED,
)

# The draft of risks made from one assessment's answers (migration 20261222_0100), one per assessment. `items` holds
# each drafted risk with its own id, its citations and its verdict (open, accepted, rewritten, sent); the draft's status
# is worked out from them on read. It leaves with its assessment, its only link, so SQL Server sees one cascade path.
risk_drafts = sa.Table(
    "risk_drafts",
    metadata,
    sa.Column("tenant_id", sa.String(64), sa.ForeignKey("tenants.id"), primary_key=True),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("project_id", sa.String(64), nullable=False),
    sa.Column("assessment_id", sa.String(64), nullable=False),
    sa.Column("items", sa.JSON(none_as_null=False), nullable=False),
    sa.Column("created_by", sa.String(64), nullable=False),
    sa.Column("created_at", sa.String(40), nullable=False),
    sa.ForeignKeyConstraint(
        ["tenant_id", "assessment_id"],
        ["risk_assessments.tenant_id", "risk_assessments.id"],
        name="fk_risk_drafts_assessment",
        ondelete="CASCADE",
    ),
    sa.UniqueConstraint("tenant_id", "team_id", "assessment_id", name="uq_risk_drafts_assessment"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

SIGNIN_TABLES = (
    signin_providers,
    signin_domains,
    signin_identities,
    signin_flows,
    password_credentials,
    password_resets,
)
TENANT_TABLES = (
    teams,
    users,
    members,
    api_keys,
    sessions,
    audit_entries,
    roles,
    role_permissions,
    role_assignments,
    *SIGNIN_TABLES,
    policies,
)

# What platform-service tells other services (on the outbox): written in the transaction that makes the
# change, delivered by its relay (relay.py) to each service that acts on the event. platform-service never
# touches another service's tables. Read by the relay across tenants.
platform_outbox = outbox_table(
    metadata, "platform_outbox", info=system("platform event outbox, read by its relay across tenants")
)
