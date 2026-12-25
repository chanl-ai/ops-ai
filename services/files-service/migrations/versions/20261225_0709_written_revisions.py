"""written_revisions: a document written section by section

One row per revision of a written document, beside the file_versions row of the same number: the number people see,
the turn, run and thread that wrote it, and where each section and its sources sit. Additive, held to the caller's
team, on PostgreSQL and SQL Server.

Revision ID: 20261225_0709_written_revisions
Revises: 20261126_0900_watch_event_links
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_store.schema import TENANT_SCOPED, isolation_ddl, isolation_drop_ddl, mssql_predicates_ddl, team_owned

revision = "20261225_0709_written_revisions"
down_revision = "20261126_0900_watch_event_links"
branch_labels = None
depends_on = None

CHAIN = "files"
ROLE = "ops_files_tenant"
SYSTEM_ROLE = "ops_files_system"
TABLE = "written_revisions"


def _marked() -> sa.Table:
    cols = [sa.Column("tenant_id", sa.String(64)), sa.Column("team", sa.String(64))]
    return sa.Table(TABLE, sa.MetaData(), *cols, info={**TENANT_SCOPED, **team_owned("team")})


def _column_type(column: sa.Column[Any]) -> str:
    return column.type.compile(dialect=mssql.dialect())


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.create_table(
        TABLE,
        sa.Column("file_id", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer, nullable=False, autoincrement=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("turn_id", sa.String(128)),
        sa.Column("run_id", sa.String(128)),
        sa.Column("thread_id", sa.String(128)),
        sa.Column("author", sa.String(320), nullable=False),
        sa.Column("author_kind", sa.String(16), nullable=False),
        # Text: escaping widens a 200 character title.
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("section_key", sa.String(64)),
        sa.Column("type_id", sa.String(64)),
        sa.Column("type_version", sa.Integer),
        sa.Column("sections", sa.JSON, nullable=False),
        sa.Column("sources", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("file_id", "version"),
    )
    op.create_index("ix_written_revisions_thread", TABLE, ["tenant_id", "thread_id"])
    if dialect == "mssql":
        for statement in mssql_predicates_ddl(CHAIN, [_marked()], column_type=_column_type, system_user=SYSTEM_ROLE):
            op.execute(statement)
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO {ROLE}")
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_ddl(_marked(), dialect, chain=CHAIN):
            op.execute(statement)


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_drop_ddl(_marked(), dialect):
            op.execute(statement)
    op.drop_table(TABLE)
