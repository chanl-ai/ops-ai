"""A base can list who of its team reaches it

kb_bases gains `access_mode`: `all` (every member of the team, as every existing base is) or `named` (only the people
kb_base_grants lists, each at `owner`, `editor` or `viewer`). A grant goes with its base. Held to the base's team.
Runs on PostgreSQL and SQL Server.

Revision ID: 20261223_0200_base_grants
Revises: 20261222_0900_source_access
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, isolation_ddl, isolation_drop_ddl, mssql_drop_default_ddl

CHAIN = "kb"
ROLE = "ops_kb_tenant"
TABLE = "kb_base_grants"

revision = "20261223_0200_base_grants"
down_revision = "20261222_0900_source_access"
branch_labels = None
depends_on = None


def _marked() -> sa.Table:
    return sa.Table(
        TABLE,
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team_id", sa.String(64)),
        info={**TENANT_SCOPED, **TEAM_OWNED},
    )


def upgrade() -> None:
    op.add_column("kb_bases", sa.Column("access_mode", sa.String(8), nullable=False, server_default="all"))
    op.create_table(
        TABLE,
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("kb_id", sa.String(64), primary_key=True),
        sa.Column("principal_id", sa.String(200), primary_key=True),
        sa.Column("level", sa.String(8), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "kb_id"], ["kb_bases.tenant_id", "kb_bases.id"], ondelete="CASCADE", name="fk_kb_grant_base"
        ),
    )
    dialect = op.get_bind().dialect.name
    if dialect not in ("postgresql", "mssql"):
        return
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO {ROLE}")
    for statement in isolation_ddl(_marked(), dialect, chain=CHAIN):
        op.execute(statement)


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_drop_ddl(_marked(), dialect):
            op.execute(statement)
    op.drop_table(TABLE)
    # SQL Server refuses to drop a column that holds a default; the helper drops one only if it is there.
    if dialect == "mssql":
        op.execute(mssql_drop_default_ddl("kb_bases", "access_mode"))
    with op.batch_alter_table("kb_bases") as b:
        b.drop_column("access_mode")
