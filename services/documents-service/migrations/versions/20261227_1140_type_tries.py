"""An unpublished document type version is tried on named files, its values kept apart from the files' reads

`document_type_tries` holds a try: the draft version, who asked and whether it still runs. `document_type_try_files`
holds one row per file with the values the draft read from it, so a deleted file's values leave with its row. One try
of a type runs at a time, held by a unique index over the running ones. Both tables are tenant scoped and team owned;
the work is a `documents_jobs` row, so the system role reads neither. Runs on PostgreSQL and SQL Server.

Revision ID: 20261227_1140_type_tries
Revises: 20261225_1744_jobs_list_index
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_store.schema import TENANT_SCOPED, isolation_ddl, isolation_drop_ddl, mssql_predicates_ddl, team_owned

revision = "20261227_1140_type_tries"
down_revision = "20261225_1744_jobs_list_index"
branch_labels = None
depends_on = None

CHAIN = "documents"
ROLE = "ops_documents_tenant"
SYSTEM_ROLE = "ops_documents_system"
TRIES = "document_type_tries"
FILES = "document_type_try_files"
TABLES = (TRIES, FILES)
RUNNING = sa.text("status = 'running'")


def _marked(name: str) -> sa.Table:
    return sa.Table(
        name,
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team", sa.String(64)),
        info={**TENANT_SCOPED, **team_owned("team")},
    )


def _column_type(column: sa.Column[Any]) -> str:
    return column.type.compile(dialect=mssql.dialect())


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.create_table(
        TRIES,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("type_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("draft", sa.Text, nullable=False),
        sa.Column("files", sa.Integer, nullable=False),
        sa.Column("asked_by", sa.String(320), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_document_type_tries_type", TRIES, ["tenant_id", "type_id"])
    op.create_index(
        "uq_document_type_tries_running",
        TRIES,
        ["tenant_id", "team", "type_id"],
        unique=True,
        postgresql_where=RUNNING,
        mssql_where=RUNNING,
    )
    op.create_table(
        FILES,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("try_id", sa.String(64), nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("file_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("records", sa.Text),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error", sa.Text),
    )
    op.create_index("ix_document_type_try_files_try", FILES, ["tenant_id", "try_id"])
    op.create_index("ix_document_type_try_files_file", FILES, ["tenant_id", "file_id"])
    tables = [_marked(t) for t in TABLES]
    if dialect == "mssql":
        for statement in mssql_predicates_ddl(CHAIN, tables, column_type=_column_type, system_user=SYSTEM_ROLE):
            op.execute(statement)
    if dialect not in ("postgresql", "mssql"):
        return
    if dialect == "postgresql":
        for name in TABLES:
            op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO {ROLE}")
    for t in tables:
        for statement in isolation_ddl(t, dialect, kind="team", chain=CHAIN):
            op.execute(statement)


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    # SQL Server refuses to drop a table its security policy still names.
    if dialect == "mssql":
        for name in TABLES:
            for statement in isolation_drop_ddl(_marked(name), "mssql"):
                op.execute(statement)
    op.drop_index("ix_document_type_try_files_file", table_name=FILES)
    op.drop_index("ix_document_type_try_files_try", table_name=FILES)
    op.drop_table(FILES)
    op.drop_index("uq_document_type_tries_running", table_name=TRIES)
    op.drop_index("ix_document_type_tries_type", table_name=TRIES)
    op.drop_table(TRIES)
