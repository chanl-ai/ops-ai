"""documents_exports: the download jobs of written documents

One row per file a person asked to have made. A team table like documents_readings: the tenant role writes it, in
the request that asks and in the job that makes the file. A unique index over the rows still being made refuses
the second of two starts that arrive together. time_zone is the asking person's, which decides the day the file
prints; without one it is the UTC day. Additive, on PostgreSQL and SQL Server.

Revision ID: 20261228_1338_documents_exports
Revises: documents_0026
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_store.schema import TENANT_SCOPED, isolation_ddl, isolation_drop_ddl, mssql_predicates_ddl, team_owned

revision = "20261228_1338_documents_exports"
down_revision = "documents_0026"
branch_labels = None
depends_on = None

CHAIN = "documents"
ROLE = "ops_documents_tenant"
SYSTEM_ROLE = "ops_documents_system"
TABLE = "documents_exports"
MAKING = "uq_documents_exports_making"


def _marked() -> sa.Table:
    cols = [sa.Column("tenant_id", sa.String(64)), sa.Column("team", sa.String(64))]
    return sa.Table(TABLE, sa.MetaData(), *cols, info={**TENANT_SCOPED, **team_owned("team")})


def _column_type(column: sa.Column[Any]) -> str:
    return column.type.compile(dialect=mssql.dialect())


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("item_id", sa.String(64), nullable=False),
        sa.Column("requested_by", sa.String(320), nullable=False),
        sa.Column("requester_email", sa.String(320), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("version", sa.Integer, nullable=False, autoincrement=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("progress", sa.Integer, nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_message", sa.String(500)),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("time_zone", sa.String(64)),
        sa.UniqueConstraint("tenant_id", "requested_by", "key_hash", name="uq_documents_exports_key"),
    )
    op.create_index("ix_documents_exports_item", TABLE, ["tenant_id", "item_id", "created_at"])
    making = sa.text("status = 'preparing'")
    columns = ["tenant_id", "requested_by", "item_id", "version", "format"]
    op.create_index(MAKING, TABLE, columns, unique=True, postgresql_where=making, mssql_where=making)
    if dialect == "mssql":
        for statement in mssql_predicates_ddl(CHAIN, [_marked()], column_type=_column_type, system_user=SYSTEM_ROLE):
            op.execute(statement)
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO {ROLE}")
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_ddl(_marked(), dialect, kind="team", chain=CHAIN):
            op.execute(statement)


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_drop_ddl(_marked(), dialect):
            op.execute(statement)
    op.drop_index(MAKING, table_name=TABLE)
    op.drop_index("ix_documents_exports_item", table_name=TABLE)
    op.drop_table(TABLE)
