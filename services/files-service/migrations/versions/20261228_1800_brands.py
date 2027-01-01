# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A team's brand: one row a save

Additive, held to the caller's team, on PostgreSQL and SQL Server. Going back drops the saved brands, and every team
has the standard look again.

Revision ID: 20261228_1800_brands
Revises: 20261228_0900_threads_by_team
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_store.schema import TENANT_SCOPED, isolation_ddl, isolation_drop_ddl, mssql_predicates_ddl, team_owned

revision = "20261228_1800_brands"
down_revision = "20261228_0900_threads_by_team"
branch_labels = None
depends_on = None

CHAIN = "files"
ROLE = "ops_files_tenant"
SYSTEM_ROLE = "ops_files_system"
TABLE = "written_brands"


def _marked() -> sa.Table:
    cols = [sa.Column("tenant_id", sa.String(64)), sa.Column("team", sa.String(64))]
    return sa.Table(TABLE, sa.MetaData(), *cols, info={**TENANT_SCOPED, **team_owned("team")})


def _column_type(column: sa.Column[Any]) -> str:
    return column.type.compile(dialect=mssql.dialect())


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.create_table(
        TABLE,
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer, nullable=False, autoincrement=False),
        sa.Column("body", sa.JSON, nullable=False),
        sa.Column("created_by", sa.String(320), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "team", "version"),
    )
    table = _marked()
    if dialect == "mssql":
        for statement in mssql_predicates_ddl(CHAIN, [table], column_type=_column_type, system_user=SYSTEM_ROLE):
            op.execute(statement)
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO {ROLE}")
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_ddl(table, dialect, chain=CHAIN):
            op.execute(statement)


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_drop_ddl(_marked(), dialect):
            op.execute(statement)
    op.drop_table(TABLE)
