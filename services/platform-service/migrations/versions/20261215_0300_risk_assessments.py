"""A risk project's assessment intake: risk_assessments, and where a project's level came from

An admin answers five questions about a project; the points give its risk level, which the submit writes to the
project's `residual`, so the Portfolio and the AI inventory read it. Each submit is kept in `risk_assessments`, with the
answers, points, level and the reviews the answers added. A team admin may instead set the level by hand with a reason,
so a project gains `level_source` (assessment or manual) and `level_reason`. The new table is owned by the project's
team and carries the team policy as `risk_projects` does: forced row-level security on PostgreSQL, a security policy on
SQL Server. It leaves with its project by cascade and has no foreign key to teams, since SQL Server refuses a second
cascade path from teams. SQL Server's golden DDL (deploy/database/golden/mssql/05-platform.sql) holds the same.

Downgrade drops the policy, the table and the two columns.

Revision ID: 20261215_0300_risk_assessments
Revises: 20261215_0200_risk_inventory
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_platform.store.lookups import SYSTEM_USER
from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, isolation_ddl, isolation_drop_ddl, mssql_predicates_ddl

revision = "20261215_0300_risk_assessments"
down_revision = "20261215_0200_risk_inventory"
branch_labels = None
depends_on = None

CHAIN = "platform"
TENANT = "ops_platform_tenant"
TABLE = "risk_assessments"
PROJECTS = "risk_projects"


def _marked() -> sa.Table:
    return sa.Table(
        TABLE,
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team_id", sa.String(64)),
        info={**TENANT_SCOPED, **TEAM_OWNED},
    )


def _column_type(column: sa.Column[Any]) -> str:
    return column.type.compile(dialect=mssql.dialect())


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.add_column(PROJECTS, sa.Column("level_source", sa.String(16)))
    op.add_column(PROJECTS, sa.Column("level_reason", sa.String(500)))
    op.create_table(
        TABLE,
        sa.Column(
            "tenant_id",
            sa.String(64),
            sa.ForeignKey("tenants.id", name="risk_assessments_tenant_id_fkey"),
            primary_key=True,
        ),
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("project_id", sa.String(64), nullable=False),
        sa.Column("answers", sa.JSON(none_as_null=False), nullable=False),
        sa.Column("points", sa.Integer(), nullable=False),
        sa.Column("level", sa.String(8), nullable=False),
        sa.Column("reviews", sa.JSON(none_as_null=False), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.String(40), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            ["risk_projects.tenant_id", "risk_projects.id"],
            name="fk_risk_assessments_project",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_risk_assessments_project", TABLE, ["tenant_id", "project_id", "created_at"])
    if dialect == "mssql":
        for statement in mssql_predicates_ddl(CHAIN, [_marked()], column_type=_column_type, system_user=SYSTEM_USER):
            op.execute(statement)
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT, INSERT ON {TABLE} TO {TENANT}")
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_ddl(_marked(), dialect, kind="team", chain=CHAIN):
            op.execute(statement)


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    # A SQL Server security policy is schema-bound to its table: DROP TABLE is refused while it stands.
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_drop_ddl(_marked(), dialect):
            op.execute(statement)
    op.drop_index("ix_risk_assessments_project", table_name=TABLE)
    op.drop_table(TABLE)
    op.drop_column(PROJECTS, "level_reason")
    op.drop_column(PROJECTS, "level_source")
