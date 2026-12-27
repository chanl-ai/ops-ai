"""Saved risk projects, the first team-owned platform table

`risk_projects` holds one row per AI Risk project: its team, name, kind, the agent or workflow it stands for (by id
only), its business line, owner, status and rating, and the id of the knowledge base made for its documents. It is
owned by a team, not the workspace, so it carries the team policy as agents-service's team tables do: forced row-level
security on PostgreSQL, and on SQL Server the platform chain's team predicate functions (made here when missing; the
chain had tenant predicates only) and a security policy over the table. A project's name is unique in its team in any
case (`name_key` holds it lowercased), its base unique in the workspace, and its subject unique in the team among
projects that have one: the index is filtered, because SQL Server lets a unique index hold one null row only.

Downgrade drops the policy, then the table; the team predicate functions stay, since creating them checks first.

Revision ID: 20261213_2000_risk_projects
Revises: 20261130_1200_chat_own_cells
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_platform.store.lookups import SYSTEM_USER
from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, isolation_ddl, isolation_drop_ddl, mssql_predicates_ddl

revision = "20261213_2000_risk_projects"
down_revision = "20261130_1200_chat_own_cells"
branch_labels = None
depends_on = None

CHAIN = "platform"
TENANT = "ops_platform_tenant"
TABLE = "risk_projects"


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
    op.create_table(
        TABLE,
        sa.Column(
            "tenant_id",
            sa.String(64),
            sa.ForeignKey("tenants.id", name="risk_projects_tenant_id_fkey"),
            primary_key=True,
        ),
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("name_key", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(24)),
        sa.Column("subject_kind", sa.String(16)),
        sa.Column("subject_id", sa.String(64)),
        sa.Column("business_line", sa.String(80)),
        sa.Column("owner_user_id", sa.String(64), nullable=False),
        sa.Column("uses_ai", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("residual", sa.String(8)),
        sa.Column("kb_id", sa.String(64), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.String(40), nullable=False),
        sa.Column("updated_at", sa.String(40), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "team_id"], ["teams.tenant_id", "teams.id"], name="fk_risk_projects_team", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "team_id", "name_key", name="uq_risk_projects_name"),
        sa.UniqueConstraint("tenant_id", "kb_id", name="uq_risk_projects_kb"),
    )
    op.create_index(
        "ux_risk_projects_subject",
        TABLE,
        ["tenant_id", "team_id", "subject_kind", "subject_id"],
        unique=True,
        postgresql_where=sa.text("subject_id IS NOT NULL AND subject_kind IS NOT NULL"),
        mssql_where=sa.text("subject_id IS NOT NULL AND subject_kind IS NOT NULL"),
    )
    op.create_index("ix_risk_projects_team", TABLE, ["tenant_id", "team_id", "residual"])
    if dialect == "mssql":
        for statement in mssql_predicates_ddl(CHAIN, [_marked()], column_type=_column_type, system_user=SYSTEM_USER):
            op.execute(statement)
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {TABLE} TO {TENANT}")
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_ddl(_marked(), dialect, kind="team", chain=CHAIN):
            op.execute(statement)


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    # A SQL Server security policy is schema-bound to its table: DROP TABLE is refused while it stands.
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_drop_ddl(_marked(), dialect):
            op.execute(statement)
    op.drop_index("ix_risk_projects_team", table_name=TABLE)
    op.drop_index("ux_risk_projects_subject", table_name=TABLE)
    op.drop_table(TABLE)
