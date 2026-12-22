"""roles: clear Approvals · decide from every role but Admin, before any code reads it

Approvals · decide becomes "approve own requests". No code checks the cell today, so a role may store it without it
meaning anything: every custom role copied from Admin does, and an edited built-in role may. Read as it is, those
roles' holders would approve their own requests the day the cell gains its meaning. This revision deletes the cell
from every role but Admin's, built-in or custom, writes one `role.self_approval` audit entry per role it clears (actor
`migration:<revision>`, the cell's scope in `before`), and raises each changed tenant's permission version once. A
second run finds nothing and writes nothing. The upgrade is set-based SQL, so it renders as offline SQL for a DBA;
an audit entry's id is made by the database from the revision, tenant, role and time of the run. The downgrade puts
each cleared cell back from its audit entry, online only.

Revision ID: 20261220_1200_self_approval_cell
Revises: 20261218_0100_audit_target_index
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import sqlalchemy as sa
from alembic import op

from ops_service_kit.ids import now_iso
from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261220_1200_self_approval_cell"
down_revision = "20261218_0100_audit_target_index"
branch_labels = None
depends_on = None

ACTOR = f"migration:{revision}"
CELL = "approvals.decide"
POLICED = ("tenants", "roles", "role_permissions", "audit_entries")

audit_entries = sa.table(
    "audit_entries",
    sa.column("id", sa.String),
    sa.column("tenant_id", sa.String),
    sa.column("team_id", sa.String),
    sa.column("actor", sa.String),
    sa.column("action", sa.String),
    sa.column("target_kind", sa.String),
    sa.column("target_id", sa.String),
    sa.column("request_id", sa.String),
    sa.column("at", sa.String),
    sa.column("detail", sa.JSON),
)


def _policed(names: tuple[str, ...]) -> list[sa.Table]:
    md = sa.MetaData()
    key = {"tenants": sa.Column("id", sa.String(64), primary_key=True)}
    return [sa.Table(n, md, key.get(n, sa.Column("tenant_id", sa.String(64))), info=TENANT_SCOPED) for n in names]


def _every_tenant(c: sa.Connection, work: Callable[[sa.Connection], None]) -> None:
    """`work` over every tenant's rows. A deploy migrates with no tenant context, and on SQL Server the security
    policies show such a login no row, so without this the revision would find nothing and change nothing; each policed
    table's policy is set aside for the transaction and put back (`backfill_ddl`)."""
    before, after = backfill_ddl(_policed(POLICED), c.dialect.name, chain="platform", kind="tenant")
    for statement in before:
        c.execute(sa.text(statement))
    work(c)
    for statement in after:
        c.execute(sa.text(statement))


# The cells this revision clears: Approvals · decide on every role but Admin.
HELD = "FROM role_permissions p WHERE p.area = 'approvals' AND p.action = 'decide' AND p.role_id <> 'admin'"


def audit_id(dialect: str, at: str, *parts: str) -> str:
    """An audit id the database makes from `parts` (SQL expressions): `aud_` and 24 hex characters of their MD5.
    With the revision and the run's time, since a downgrade keeps the audit entries and a later upgrade writes
    new ones."""
    joined = ", ':', ".join([f"'{revision}'", *parts, f"'{at}'"])
    if dialect == "mssql":
        return f"CONCAT('aud_', LOWER(SUBSTRING(CONVERT(VARCHAR(64), HASHBYTES('MD5', CONCAT({joined})), 2), 1, 24)))"
    return f"CONCAT('aud_', SUBSTRING(md5(CONCAT({joined})) FROM 1 FOR 24))"


def statements(dialect: str, at: str) -> list[str]:
    """The upgrade's writes, in order: an audit entry per cleared cell, each changed tenant's version up once, then
    the cells deleted."""
    scope = "REPLACE(REPLACE(p.scope, '\\', '\\\\'), '\"', '\\\"')"
    detail = (
        f'CONCAT(\'{{"changed": ["{CELL}"], "before": {{"{CELL}": "\', {scope}, \'"}}, "after": {{"{CELL}": null}}}}\')'
    )
    if dialect == "postgresql":
        detail = f"CAST({detail} AS JSON)"
    ident = audit_id(dialect, at, "p.tenant_id", "p.role_id")
    return [
        "INSERT INTO audit_entries (id, tenant_id, team_id, actor, action, target_kind, target_id, request_id, at,"
        f" detail) SELECT {ident}, p.tenant_id, NULL, '{ACTOR}', 'role.self_approval', 'role', p.role_id,"
        f" '{ACTOR[:64]}', '{at}', {detail} {HELD}",
        f"UPDATE tenants SET permission_version = permission_version + 1 WHERE id IN (SELECT p.tenant_id {HELD})",
        "DELETE FROM role_permissions WHERE area = 'approvals' AND action = 'decide' AND role_id <> 'admin'",
    ]


def writes(dialect: str, at: str) -> list[str]:
    """Every role but Admin loses the cell, each with its audit entry; a tenant's version rises once. The writes run
    with each policed table's isolation set aside (`backfill_ddl`), since a deploy migrates with no tenant context."""
    before, after = backfill_ddl(_policed(POLICED), dialect, chain="platform", kind="tenant")
    return [*before, *statements(dialect, at), *after]


def clear(c: sa.Connection) -> None:
    """The upgrade's writes on `c`, for a second run."""
    for statement in writes(c.dialect.name, now_iso()):
        c.execute(sa.text(statement))


def upgrade() -> None:
    for statement in writes(op.get_bind().dialect.name, now_iso()):
        op.execute(statement)


def downgrade() -> None:
    """Each cell this revision cleared goes back with the scope its audit entry names, where the role still exists
    and holds no such cell; the audit entries stay, since the audit log is append-only."""
    _every_tenant(op.get_bind(), _put_back)


def _put_back(c: sa.Connection) -> None:
    rows = c.execute(
        sa.text(
            "SELECT tenant_id, target_id, detail FROM audit_entries WHERE actor = :a AND action = 'role.self_approval'"
        ),
        {"a": ACTOR},
    ).all()
    tenants: set[str] = set()
    for tenant, role, detail in rows:
        held: dict[str, Any] = json.loads(detail) if isinstance(detail, str) else dict(detail)
        scope = held.get("before", {}).get(CELL)
        exists = c.execute(
            sa.text(
                "SELECT (SELECT COUNT(*) FROM roles WHERE tenant_id = :t AND id = :r), "
                "(SELECT COUNT(*) FROM role_permissions WHERE tenant_id = :t AND role_id = :r "
                "AND area = 'approvals' AND action = 'decide')"
            ),
            {"t": tenant, "r": role},
        ).one()
        if scope and exists[0] and not exists[1]:
            c.execute(
                sa.text(
                    "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
                    "VALUES (:t, :r, 'approvals', 'decide', :s)"
                ),
                {"t": tenant, "r": role, "s": scope},
            )
            tenants.add(tenant)
    for tenant in sorted(tenants):
        c.execute(
            sa.text("UPDATE tenants SET permission_version = permission_version + 1 WHERE id = :t"), {"t": tenant}
        )
