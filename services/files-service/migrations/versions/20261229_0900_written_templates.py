# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A team's templates

Additive, held to the caller's team, on PostgreSQL and SQL Server. Going back drops the templates; documents made
from one keep their own words, and a seed puts the starters back.

Revision ID: 20261229_0900_written_templates
Revises: 20261228_1800_brands
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_store.schema import TENANT_SCOPED, isolation_ddl, isolation_drop_ddl, mssql_predicates_ddl, team_owned

revision = "20261229_0900_written_templates"
down_revision = "20261228_1800_brands"
branch_labels = None
depends_on = None

CHAIN = "files"
ROLE = "ops_files_tenant"
SYSTEM_ROLE = "ops_files_system"
TABLE = "written_templates"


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
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name", sa.Unicode(200), nullable=False),
        sa.Column("name_key", sa.Unicode(200), nullable=False),
        sa.Column("description", sa.Unicode(1000), nullable=False),
        sa.Column("version", sa.Integer, nullable=False, autoincrement=False),
        sa.Column("seed_version", sa.Integer),
        sa.Column("preview", sa.JSON, nullable=False),
        sa.Column("body", sa.JSON, nullable=False),
        sa.Column("created_by", sa.String(320), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "team", "id"),
        sa.UniqueConstraint("tenant_id", "team", "name_key", name="uq_written_templates_name"),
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
