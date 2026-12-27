"""SAML providers get their own addresses and a list of trusted certificates

Addresses.
A provider id is chosen by a workspace's admin and is unique within that workspace only, so it cannot name a provider
in a URL that any identity provider may post to. `sp_id` is a random id set when a provider is created; the consumer
URL `/v1/auth/saml/acs/{sp_id}` and metadata `/v1/auth/saml/metadata/{sp_id}` carry it, and the unique index makes
it name one provider across workspaces. Providers saved before this revision keep a null `sp_id` and the shared
consumer URL. `platform_signin_sp` finds the provider an address names, before the tenant is known, and returns only
what the consumer route needs: tenant, provider, kind, whether it is on and whether its app-portal tile is.

Certificates. `signin_certificates` holds every signing certificate a provider is trusted with, keyed by provider and
SHA-256 fingerprint (two workspaces may trust one provider's certificate), with its dates, where it came from
(metadata, upload, manual), when it was removed, and the last expiry warning sent. Its own table, so the daily watch
finds expiring rows with one indexed query. Each provider's `config.certificate` is copied in as `manual`; the key stays
readable for one release. `platform_signin_watch` lists the SAML providers of open workspaces for that watch.

Groups. `signin_group_rules` replaces `config.groups.map`: each rule is copied in, the map leaves the config, and
`source` stays there. `signin_grants` records where a membership came from, so a sign-in can remove only what a group
gave. It is filled from the audit log: each `member.jit` entry whose membership is still active becomes a `jit` grant;
each `member.group` entry becomes a `group` grant naming the provider's one rule into that membership's team with that
role, or naming no rule when no single rule explains it; it still counts as given by groups. A membership with no
entry at all counts as given by hand and is never removed by a sign-in.

Test sign-in. `signin_flows.test_result` holds what a test round trip got back, for the admin who started it.

Break-glass. `signin_break_glass` names the Security admins who may sign in by password while the workspace's
`companySignInRequired` policy is on, with when each last did.

Every look-up and every id takes the workspace with the provider's id. The step can be started again after it stopped
part of the way, on SQL Server too, where a stop may leave the tables made before it: what is there already is left as
it is, and a row that was copied is not copied twice. The way down puts each provider's group rules back in its config.

Revision ID: 0034_saml_sign_in
Revises: 0033_agent_changes_approvals
"""

from __future__ import annotations

import hashlib
import json
from typing import cast

import sqlalchemy as sa
from alembic import op
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from ops_store.schema import TENANT_SCOPED, isolation_drop_ddl

revision = "0034_saml_sign_in"
down_revision = "0033_agent_changes_approvals"
branch_labels = None
depends_on = None

TENANT = "ops_platform_tenant"
LOOKUP = "ops_platform_lookup"
PINNED = "SET search_path = pg_catalog, public, pg_temp"
SIGNATURE = "platform_signin_sp(p_sp_id text)"
RETURNS = "RETURNS TABLE (tenant_id varchar, provider_id varchar, kind varchar, enabled boolean, tiles boolean)"
# PostgreSQL only: upgrade() creates these functions on PostgreSQL alone; config is a json column.
BODY = (
    "SELECT p.tenant_id, p.id, p.kind, p.enabled, COALESCE(json_extract_path_text(p.config, 'tiles')::boolean, true) "
    "FROM public.signin_providers p WHERE p.sp_id = p_sp_id"
)

WATCH = "platform_signin_watch()"
WATCH_RETURNS = "RETURNS TABLE (tenant_id varchar, provider_id varchar)"
WATCH_BODY = (
    "SELECT p.tenant_id, p.id FROM public.signin_providers p JOIN public.tenants t ON t.id = p.tenant_id "
    "WHERE p.kind = 'saml' AND t.status = 'active'"
)
TABLES = ("signin_certificates", "signin_group_rules", "signin_grants", "signin_break_glass")
FUNCTIONS = {SIGNATURE: (RETURNS, BODY), WATCH: (WATCH_RETURNS, WATCH_BODY)}


def _id(prefix: str, *parts: object) -> str:
    """The same row of the same workspace gets the same id on every run."""
    return prefix + hashlib.sha256("/".join(map(str, parts)).encode()).hexdigest()[:32]


def _has(table: str, part: str = "") -> bool:
    """Whether the table, or its column or index named `part`, was made by a run that stopped."""
    look = sa.inspect(op.get_bind())
    if not look.has_table(table):
        return False
    return not part or part in {c["name"] for c in (*look.get_columns(table), *look.get_indexes(table))}


def _add_column(table: str, column: sa.Column[str]) -> None:
    if not _has(table, column.name):
        op.add_column(table, column)


def _create_index(name: str, table: str, columns: list[str], **options: object) -> None:
    if not _has(table, name):
        op.create_index(name, table, columns, **options)  # type: ignore[arg-type]


def _create_table(name: str, *parts: sa.schema.SchemaItem) -> None:
    if not _has(name):
        op.create_table(name, *parts)


def _iso(t: object) -> str:
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")  # type: ignore[attr-defined]


def _backfill() -> None:
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT tenant_id, id, config, created_at FROM signin_providers WHERE kind = 'saml'"))
    held = {
        tuple(r) for r in bind.execute(sa.text("SELECT tenant_id, provider_id, fingerprint FROM signin_certificates"))
    }
    for tenant_id, provider_id, stored, created_at in rows.all():
        config = _json(stored)
        pem = config.get("certificate")
        try:
            cert = x509.load_pem_x509_certificate(str(pem).encode())
        except ValueError:
            continue
        fingerprint = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
        if (tenant_id, provider_id, fingerprint) in held:
            continue
        bind.execute(
            sa.text(
                "INSERT INTO signin_certificates (tenant_id, provider_id, fingerprint, pem, not_before, not_after, "
                "source, added_at, added_by) VALUES (:t, :p, :f, :pem, :nb, :na, 'manual', :at, 'migration')"
            ),
            {
                "t": tenant_id,
                "p": provider_id,
                "f": fingerprint,
                "pem": cert.public_bytes(serialization.Encoding.PEM).decode(),
                "nb": _iso(cert.not_valid_before_utc),
                "na": _iso(cert.not_valid_after_utc),
                "at": created_at,
            },
        )


def _json(stored: object) -> dict[str, object]:
    return json.loads(stored) if isinstance(stored, str) else dict(stored or {})  # type: ignore[call-overload]


def _backfill_groups() -> None:
    bind = op.get_bind()
    providers = bind.execute(sa.text("SELECT tenant_id, id, config, created_at FROM signin_providers")).all()
    copied = "SELECT tenant_id, provider_id, team_id, role, group_value, id FROM signin_group_rules"
    held = {tuple(r)[:5] for r in bind.execute(sa.text(copied))}
    for tenant_id, provider_id, stored, created_at in providers:
        config = _json(stored)
        groups = _json(config.get("groups"))
        mapped = cast(list[dict[str, object]], groups.pop("map", None) or [])
        for n, rule in enumerate(mapped):  # type: ignore[arg-type]
            team = str(rule["team"])  # type: ignore[index]
            if (
                bind.execute(
                    sa.text("SELECT 1 FROM teams WHERE id = :t AND tenant_id = :n"), {"t": team, "n": tenant_id}
                ).first()
                is None
            ):
                continue
            role, group = str(rule["role"]), str(rule["group"])  # type: ignore[index]
            if (tenant_id, provider_id, team, role, group) in held:
                continue
            bind.execute(
                sa.text(
                    "INSERT INTO signin_group_rules (id, tenant_id, provider_id, group_value, team_id, role, "
                    "created_at, created_by) VALUES (:i, :t, :p, :g, :team, :r, :at, 'migration')"
                ),
                {"i": _id("sgr_", tenant_id, provider_id, n), "t": tenant_id, "p": provider_id, "g": group,
                 "team": team, "r": role, "at": created_at},
            )  # fmt: skip
        if mapped:
            config["groups"] = groups
            bind.execute(
                sa.text("UPDATE signin_providers SET config = :c WHERE tenant_id = :t AND id = :p"),
                {"c": json.dumps(config), "t": tenant_id, "p": provider_id},
            )
    rules: dict[tuple[str, ...], list[str]] = {}
    for *where, _group, rule_id in bind.execute(sa.text(copied)):
        rules.setdefault(tuple(where), []).append(rule_id)
    known = {(p[0], p[1]) for p in providers}
    given = {
        tuple(r) for r in bind.execute(sa.text("SELECT member_id, provider_id, why, granted_at FROM signin_grants"))
    }
    entries = bind.execute(
        sa.text(
            "SELECT a.id, a.tenant_id, a.target_id, a.action, a.detail, a.at, m.team_id, m.role FROM audit_entries a "
            "JOIN members m ON m.id = a.target_id AND m.tenant_id = a.tenant_id "
            "WHERE a.action IN ('member.jit', 'member.group') AND m.status = 'active' ORDER BY a.at"
        )
    ).all()
    for entry_id, tenant_id, member_id, action, detail, at, team, role in entries:
        provider = str(_json(detail).get("provider") or "")
        why = "jit" if action == "member.jit" else "group"
        if (tenant_id, provider) not in known or (member_id, provider, why, at) in given:
            continue
        found = rules.get((tenant_id, provider, team, role), [])
        bind.execute(
            sa.text(
                "INSERT INTO signin_grants (id, tenant_id, member_id, provider_id, rule_id, why, granted_at) "
                "VALUES (:i, :t, :m, :p, :r, :w, :at)"
            ),
            {"i": _id("sgt_", tenant_id, entry_id), "t": tenant_id, "m": member_id, "p": provider,
             "r": found[0] if why == "group" and len(found) == 1 else None, "w": why, "at": at},
        )  # fmt: skip


def _provider_key(name: str) -> sa.ForeignKeyConstraint:
    """A row's provider of its own tenant. SQL Server needs the referenced columns in the order of a key it holds
    (signin_providers' is (id, tenant_id) there, as the golden DDL makes it); PostgreSQL takes the original order."""
    if op.get_bind().dialect.name == "mssql":
        cols, refs = ["provider_id", "tenant_id"], ["signin_providers.id", "signin_providers.tenant_id"]
    else:
        cols, refs = ["tenant_id", "provider_id"], ["signin_providers.tenant_id", "signin_providers.id"]
    return sa.ForeignKeyConstraint(cols, refs, name=name, ondelete="CASCADE")


def _rule_key() -> sa.ForeignKey:
    """SET NULL on PostgreSQL. SQL Server refuses it (error 1785): a provider's delete reaches signin_grants by its own
    key and through signin_group_rules, so the key is NO ACTION there, named as the golden DDL names it
    (`NO_SECOND_CASCADE` in deploy/database/mssql.py); the store clears a grant's rule before deleting the rule."""
    if op.get_bind().dialect.name == "mssql":
        return sa.ForeignKey("signin_group_rules.id", name="signin_grants_rule_id_fkey", ondelete="NO ACTION")
    return sa.ForeignKey("signin_group_rules.id", ondelete="SET NULL")


def _put_groups_back() -> None:
    bind = op.get_bind()
    maps: dict[tuple[str, str], list[dict[str, str]]] = {}
    rows = "SELECT tenant_id, provider_id, group_value, team_id, role FROM signin_group_rules ORDER BY 3, 4"
    for tenant_id, provider_id, group, team, role in bind.execute(sa.text(rows)):
        maps.setdefault((tenant_id, provider_id), []).append({"group": group, "team": team, "role": role})
    for tenant_id, provider_id, stored in bind.execute(
        sa.text("SELECT tenant_id, id, config FROM signin_providers")
    ).all():
        if (tenant_id, provider_id) not in maps:
            continue
        config = _json(stored)
        config["groups"] = {**_json(config.get("groups")), "map": maps[tenant_id, provider_id]}
        bind.execute(
            sa.text("UPDATE signin_providers SET config = :c WHERE tenant_id = :t AND id = :p"),
            {"c": json.dumps(config), "t": tenant_id, "p": provider_id},
        )


def upgrade() -> None:
    _add_column("signin_providers", sa.Column("sp_id", sa.String(40)))
    # SQL Server's unique index holds one NULL only, so it is filtered there, as the golden DDL makes it.
    _create_index(
        "ux_signin_providers_sp_id",
        "signin_providers",
        ["sp_id"],
        unique=True,
        mssql_where=sa.text("sp_id IS NOT NULL"),
    )
    _create_table(
        "signin_certificates",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("provider_id", sa.String(64), primary_key=True),
        sa.Column("fingerprint", sa.String(64), primary_key=True),
        sa.Column("pem", sa.Text, nullable=False),
        sa.Column("not_before", sa.String(40), nullable=False),
        sa.Column("not_after", sa.String(40), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("added_at", sa.String(40), nullable=False),
        sa.Column("added_by", sa.String(64), nullable=False),
        sa.Column("removed_at", sa.String(40)),
        sa.Column("warned", sa.String(16)),
        _provider_key("fk_signin_certificates_provider"),
    )
    _create_index("ix_signin_certificates_not_after", "signin_certificates", ["not_after"])
    _create_table(
        "signin_group_rules",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column("provider_id", sa.String(64), nullable=False),
        sa.Column("group_value", sa.String(255), nullable=False),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("created_at", sa.String(40), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.UniqueConstraint("provider_id", "group_value", "team_id", name="uq_signin_group_rules"),
        _provider_key("fk_signin_group_rules_provider"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "team_id"], ["teams.tenant_id", "teams.id"], name="fk_signin_group_rules_team"
        ),
    )
    _create_table(
        "signin_grants",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
        sa.Column(
            "member_id", sa.String(64), sa.ForeignKey("members.id", ondelete="CASCADE"), nullable=False, index=True
        ),
        sa.Column("provider_id", sa.String(64), nullable=False),
        sa.Column("rule_id", sa.String(64), _rule_key()),
        sa.Column("why", sa.String(8), nullable=False),
        sa.Column("granted_at", sa.String(40), nullable=False),
        _provider_key("fk_signin_grants_provider"),
    )
    # A stop may fall between a table and its indexes.
    for table, column in (
        ("signin_group_rules", "tenant_id"),
        ("signin_grants", "tenant_id"),
        ("signin_grants", "member_id"),
    ):
        _create_index(f"ix_{table}_{column}", table, [column])
    _create_table(
        "signin_break_glass",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), primary_key=True),
        sa.Column("added_by", sa.String(64), nullable=False),
        sa.Column("added_at", sa.String(40), nullable=False),
        sa.Column("last_used_at", sa.String(40)),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            name="fk_signin_break_glass_user",
            ondelete="CASCADE",
        ),
    )
    _add_column("signin_flows", sa.Column("test_result", sa.JSON(none_as_null=True)))
    _backfill()
    _backfill_groups()
    if op.get_bind().dialect.name != "postgresql":
        return
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {TENANT}")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant ON {table}")
        op.execute(
            f"CREATE POLICY {table}_tenant ON {table} "
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
    for signature, (returns, body) in FUNCTIONS.items():
        op.execute(
            f"CREATE OR REPLACE FUNCTION {signature} {returns} AS $$ {body} $$ "
            f"LANGUAGE sql STABLE SECURITY DEFINER {PINNED}"
        )
        op.execute(f"ALTER FUNCTION {signature} OWNER TO {LOOKUP}")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {TENANT}")


def downgrade() -> None:
    _put_groups_back()
    if op.get_bind().dialect.name == "postgresql":
        for signature in FUNCTIONS:
            op.execute(f"DROP FUNCTION {signature}")
    if op.get_bind().dialect.name == "mssql":
        # 0042 makes the tables' SQL Server security policies, which are schema-bound to them: DROP TABLE is refused
        # while they stand.
        for name in TABLES:
            table = sa.Table(name, sa.MetaData(), sa.Column("tenant_id", sa.String(64)), info=TENANT_SCOPED)
            for statement in isolation_drop_ddl(table, "mssql"):
                op.execute(statement)
    op.drop_column("signin_flows", "test_result")
    op.drop_table("signin_break_glass")
    op.drop_table("signin_grants")
    op.drop_table("signin_group_rules")
    op.drop_table("signin_certificates")
    op.drop_index("ux_signin_providers_sp_id", table_name="signin_providers")
    op.drop_column("signin_providers", "sp_id")
