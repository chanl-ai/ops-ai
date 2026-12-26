"""roles: clear Approvals · decide from every role but Admin, before any code reads it

Approvals · decide becomes "approve own requests". No code checks the cell today, so a role may store it without it
meaning anything: every custom role copied from Admin does, and an edited built-in role may. Read as it is, those
roles' holders would approve their own requests the day the cell gains its meaning. This revision deletes the cell
from every role but Admin's, built-in or custom, writes one `role.self_approval` audit entry per role it clears (actor
`migration:<revision>`, the cell's scope in `before`), and raises each changed tenant's permission version once. A
second run finds nothing and writes nothing. An audit entry's id is made by the database from the revision, tenant,
role and time of the run. The downgrade puts each cleared cell back from the latest run's audit entries. Both ways
are set-based SQL, so they render as offline SQL for a DBA.

Revision ID: 20261220_1200_self_approval_cell
Revises: 20261218_0100_audit_target_index
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261220_1200_self_approval_cell"
down_revision = "20261218_0100_audit_target_index"
branch_labels = None
depends_on = None

ACTOR = f"migration:{revision}"
CELL = "approvals.decide"
POLICED = ("tenants", "roles", "role_permissions", "audit_entries")


def _policed(names: tuple[str, ...]) -> list[sa.Table]:
    md = sa.MetaData()
    key = {"tenants": sa.Column("id", sa.String(64), primary_key=True)}
    return [sa.Table(n, md, key.get(n, sa.Column("tenant_id", sa.String(64))), info=TENANT_SCOPED) for n in names]


def clock(dialect: str) -> tuple[list[str], str]:
    """(before, at): the run's time from the database, one value for every statement of a run. A script rendered
    offline runs later, and may run again after a downgrade, so a time written at render would repeat audit ids."""
    if dialect == "mssql":
        # The session keeps the value between batches, where a T-SQL variable ends with its batch.
        name = "N'ops_migration_at'"
        keep = (
            "DECLARE @at NVARCHAR(40) = CONCAT(CONVERT(NVARCHAR(23), SYSUTCDATETIME(), 126), 'Z')"
            f" EXEC sp_set_session_context {name}, @at"
        )
        return [keep], f"CAST(SESSION_CONTEXT({name}) AS NVARCHAR(40))"
    return [], "TO_CHAR(NOW() AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.MS\"Z\"')"


# The cells this revision clears: Approvals · decide on every role but Admin.
HELD = "FROM role_permissions p WHERE p.area = 'approvals' AND p.action = 'decide' AND p.role_id <> 'admin'"


def audit_id(dialect: str, at: str, *parts: str) -> str:
    """An audit id the database makes from `parts` (SQL expressions): `aud_` and 24 hex characters of their MD5.
    With the revision and the run's time, since a downgrade keeps the audit entries and a later upgrade writes
    new ones."""
    joined = ", ':', ".join([f"'{revision}'", *parts, at])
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
        f" '{ACTOR[:64]}', {at}, {detail} {HELD}",
        f"UPDATE tenants SET permission_version = permission_version + 1 WHERE id IN (SELECT p.tenant_id {HELD})",
        "DELETE FROM role_permissions WHERE area = 'approvals' AND action = 'decide' AND role_id <> 'admin'",
    ]


def restores(dialect: str) -> list[str]:
    """The downgrade's writes, in order: each changed tenant's version up once, then the cells back with the scope the
    latest run's audit entries name, where the role still exists and holds no such cell."""
    if dialect == "mssql":
        scope = f"JSON_VALUE(a.detail, '$.before.\"{CELL}\"')"
    else:
        scope = f"json_extract_path_text(a.detail, 'before', '{CELL}')"
    mine = f"actor = '{ACTOR}'"
    cleared = (
        "FROM audit_entries a JOIN roles r ON r.tenant_id = a.tenant_id AND r.id = a.target_id"
        f" WHERE a.{mine} AND a.at = (SELECT MAX(b.at) FROM audit_entries b WHERE b.{mine}) AND {scope} IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = a.tenant_id AND p.role_id = a.target_id"
        " AND p.area = 'approvals' AND p.action = 'decide')"
    )
    return [
        f"UPDATE tenants SET permission_version = permission_version + 1 WHERE id IN (SELECT a.tenant_id {cleared})",
        "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope)"
        f" SELECT a.tenant_id, a.target_id, 'approvals', 'decide', {scope} {cleared}",
    ]


def _over_every_tenant(dialect: str, statements: list[str]) -> list[str]:
    """`statements` with each policed table's isolation set aside (`backfill_ddl`), since a deploy migrates with no
    tenant context and SQL Server's security policies would show it no row."""
    before, after = backfill_ddl(_policed(POLICED), dialect, chain="platform", kind="tenant")
    return [*before, *statements, *after]


def writes(dialect: str) -> list[str]:
    """Every role but Admin loses the cell, each with its audit entry; a tenant's version rises once."""
    before, at = clock(dialect)
    return _over_every_tenant(dialect, [*before, *statements(dialect, at)])


def clear(c: sa.Connection) -> None:
    """The upgrade's writes on `c`, for a second run."""
    for statement in writes(c.dialect.name):
        c.execute(sa.text(statement))


def upgrade() -> None:
    for statement in writes(op.get_bind().dialect.name):
        op.execute(statement)


def downgrade() -> None:
    """The audit entries stay, since the audit log is append-only."""
    dialect = op.get_bind().dialect.name
    for statement in _over_every_tenant(dialect, restores(dialect)):
        op.execute(statement)
