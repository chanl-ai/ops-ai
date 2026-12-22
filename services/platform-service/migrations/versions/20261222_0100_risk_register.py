"""A risk project's register, its drafts and sign-off times, and the AI Risk permission

`risk_entries` holds a project's risks: scores worked out by the server, an owner, a mitigation and a due date. A risk
accepted from a draft keeps the draft item's id, unique per team, so a retried accept adds one risk. `risk_drafts` holds
the risks drafted from one assessment's answers, one draft per assessment, its items as JSON. Both are owned by the
project's team and carry the team policy as `risk_projects` does. Neither has a foreign key to teams, since SQL Server
refuses a second cascade path from teams: a risk leaves with its project, a draft with its assessment. A project gains
`sign_off_requested_at` and `approved_at`, and an assessment's review list may now be changed in place.

The AI Risk area opens with one cell, `risk.manage`. Every role holding `access.manage` gains it with scope `all`, so
whoever ran AI Risk the day before still does; each changed tenant's permission version rises once. A second run finds
nothing and writes nothing. SQL Server's golden DDL (deploy/database/golden/mssql/05-platform.sql) holds the same.

Downgrade removes every `risk` cell, the policies, the tables and the two columns.

Revision ID: 20261222_0100_risk_register
Revises: 20261220_1300_self_approve_reset
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_platform.store.lookups import SYSTEM_USER
from ops_store.schema import (
    TEAM_OWNED,
    TENANT_SCOPED,
    backfill_ddl,
    isolation_ddl,
    isolation_drop_ddl,
    mssql_predicates_ddl,
)

revision = "20261222_0100_risk_register"
down_revision = "20261220_1300_self_approve_reset"
branch_labels = None
depends_on = None

CHAIN = "platform"
TENANT = "ops_platform_tenant"
PROJECTS = "risk_projects"
ENTRIES = "risk_entries"
DRAFTS = "risk_drafts"
POLICED = ("tenants", "role_permissions")


def _marked(name: str) -> sa.Table:
    return sa.Table(
        name,
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team_id", sa.String(64)),
        info={**TENANT_SCOPED, **TEAM_OWNED},
    )


def _column_type(column: sa.Column[Any]) -> str:
    return column.type.compile(dialect=mssql.dialect())


def _tenant_fk(table: str) -> sa.Column[Any]:
    return sa.Column(
        "tenant_id", sa.String(64), sa.ForeignKey("tenants.id", name=f"{table}_tenant_id_fkey"), primary_key=True
    )


def _policed(names: tuple[str, ...]) -> list[sa.Table]:
    md = sa.MetaData()
    key = {"tenants": sa.Column("id", sa.String(64), primary_key=True)}
    return [sa.Table(n, md, key.get(n, sa.Column("tenant_id", sa.String(64))), info=TENANT_SCOPED) for n in names]


def _every_tenant(c: sa.Connection, work: Callable[[sa.Connection], None]) -> None:
    """`work` over every tenant's rows: a deploy migrates with no tenant context, and on SQL Server the security
    policies show such a login no row, so each policed table's policy is set aside for the transaction and put back."""
    before, after = backfill_ddl(_policed(POLICED), c.dialect.name, chain=CHAIN, kind="tenant")
    for statement in before:
        c.execute(sa.text(statement))
    work(c)
    for statement in after:
        c.execute(sa.text(statement))


# The roles this revision gives the cell: each holding `access.manage` and no `risk.manage` yet.
MISSING = (
    "FROM role_permissions p WHERE p.area = 'access' AND p.action = 'manage' AND NOT EXISTS ("
    "SELECT 1 FROM role_permissions r WHERE r.tenant_id = p.tenant_id AND r.role_id = p.role_id "
    "AND r.area = 'risk' AND r.action = 'manage')"
)


def grants(dialect: str) -> list[str]:
    """`risk.manage` (all) to every role in MISSING, as plain SQL so the revision renders for a DBA bundle. A changed
    tenant's version rises once, so the bump runs before the insert empties MISSING. The writes run with each policed
    table's isolation set aside (`backfill_ddl`), since a deploy migrates with no tenant context."""
    before, after = backfill_ddl(_policed(POLICED), dialect, chain=CHAIN, kind="tenant")
    return [
        *before,
        f"UPDATE tenants SET permission_version = permission_version + 1 WHERE id IN (SELECT p.tenant_id {MISSING})",
        "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
        f"SELECT p.tenant_id, p.role_id, 'risk', 'manage', 'all' {MISSING}",
        *after,
    ]


def _revoke(c: sa.Connection) -> None:
    tenants = [t for (t,) in c.execute(sa.text("SELECT DISTINCT tenant_id FROM role_permissions WHERE area = 'risk'"))]
    c.execute(sa.text("DELETE FROM role_permissions WHERE area = 'risk'"))
    for tenant in sorted(tenants):
        c.execute(
            sa.text("UPDATE tenants SET permission_version = permission_version + 1 WHERE id = :t"), {"t": tenant}
        )


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.add_column(PROJECTS, sa.Column("sign_off_requested_at", sa.String(40)))
    op.add_column(PROJECTS, sa.Column("approved_at", sa.String(40)))
    op.create_table(
        ENTRIES,
        _tenant_fk(ENTRIES),
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("project_id", sa.String(64), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("category", sa.String(80), nullable=False),
        sa.Column("likelihood", sa.Integer(), nullable=False),
        sa.Column("impact", sa.Integer(), nullable=False),
        sa.Column("residual_likelihood", sa.Integer()),
        sa.Column("residual_impact", sa.Integer()),
        sa.Column("inherent_score", sa.Integer(), nullable=False),
        sa.Column("residual_score", sa.Integer()),
        sa.Column("owner_user_id", sa.String(64)),
        sa.Column("mitigation", sa.String(2000)),
        sa.Column("due_on", sa.String(10)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("cause", sa.String(1000)),
        sa.Column("consequence", sa.String(1000)),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.Column("draft_item_id", sa.String(64)),
        sa.Column("revision", sa.Integer(), nullable=False),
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
    )
    op.create_index("ix_risk_entries_project", ENTRIES, ["tenant_id", "team_id", "project_id", "status", "created_at"])
    op.create_index("ix_risk_entries_category", ENTRIES, ["tenant_id", "team_id", "status", "category"])
    drafted = sa.text("draft_item_id IS NOT NULL")
    op.create_index(
        "ux_risk_entries_draft_item",
        ENTRIES,
        ["tenant_id", "team_id", "draft_item_id"],
        unique=True,
        postgresql_where=drafted,
        mssql_where=drafted,
        sqlite_where=drafted,
    )
    op.create_table(
        DRAFTS,
        _tenant_fk(DRAFTS),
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
    )
    marked = [_marked(ENTRIES), _marked(DRAFTS)]
    if dialect == "mssql":
        for statement in mssql_predicates_ddl(CHAIN, marked, column_type=_column_type, system_user=SYSTEM_USER):
            op.execute(statement)
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {ENTRIES}, {DRAFTS} TO {TENANT}")
        op.execute(f"GRANT UPDATE ON risk_assessments TO {TENANT}")
    if dialect in ("postgresql", "mssql"):
        for table in marked:
            for statement in isolation_ddl(table, dialect, kind="team", chain=CHAIN):
                op.execute(statement)
    for statement in grants(dialect):
        op.execute(statement)


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    _every_tenant(op.get_bind(), _revoke)
    # A SQL Server security policy is schema-bound to its table: DROP TABLE is refused while it stands.
    if dialect in ("postgresql", "mssql"):
        for table in (_marked(DRAFTS), _marked(ENTRIES)):
            for statement in isolation_drop_ddl(table, dialect):
                op.execute(statement)
    op.drop_table(DRAFTS)
    op.drop_index("ux_risk_entries_draft_item", table_name=ENTRIES)
    op.drop_index("ix_risk_entries_category", table_name=ENTRIES)
    op.drop_index("ix_risk_entries_project", table_name=ENTRIES)
    op.drop_table(ENTRIES)
    if dialect == "postgresql":
        op.execute(f"REVOKE UPDATE ON risk_assessments FROM {TENANT}")
    op.drop_column(PROJECTS, "approved_at")
    op.drop_column(PROJECTS, "sign_off_requested_at")
