"""A file splits into the documents it holds

Revision ID: documents_0025
Revises: documents_0024

A packet (a loan file of statements, pay stubs and a W-2) is split into segments, each a run of pages with a team
document type, or none for pages that fit no type. `file_splits` holds one split per file version and type set,
`split_segments` its documents, and `split_corrections` every partition a person saved with what it replaced. A
segment's read is an ordinary extraction; `extractions.segment_id` names the segment that first asked for it. Every
table is tenant scoped and team owned like `extractions`; the restart reads queued splits and segments as the system
role. Runs on PostgreSQL and SQL Server.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_store.schema import TENANT_SCOPED, isolation_ddl, isolation_drop_ddl, mssql_predicates_ddl, team_owned

revision = "documents_0025"
down_revision = "documents_0024"
branch_labels = None
depends_on = None

CHAIN = "documents"
ROLE = "ops_documents_tenant"
SYSTEM_ROLE = "ops_documents_system"
TABLES = ("file_splits", "split_segments", "split_corrections")
# What the restart reads across tenants: queued splits, and segments whose read was asked.
SYSTEM_READS = ("file_splits", "split_segments")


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
        "file_splits",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("file_id", sa.String(64), nullable=False),
        sa.Column("file_digest", sa.String(64), nullable=False),
        sa.Column("type_ids", sa.Text),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False, server_default="0"),
        sa.Column("alias", sa.String(64), nullable=False),
        sa.Column("page_count", sa.Integer),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error", sa.Text),
        sa.Column("asked_by", sa.String(320), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("input_tokens", sa.Integer),
        sa.Column("output_tokens", sa.Integer),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("tenant_id", "key_hash", name="uq_file_splits_key"),
    )
    op.create_index("ix_file_splits_status", "file_splits", ["status"])
    op.create_index("ix_file_splits_file", "file_splits", ["tenant_id", "file_id"])
    op.create_table(
        "split_segments",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("split_id", sa.String(64), nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("type_id", sa.String(64)),
        sa.Column("pages", sa.Text, nullable=False),
        sa.Column("confidence", sa.String(8), nullable=False),
        sa.Column("quote", sa.Text),
        sa.Column("extraction_id", sa.String(64)),
        sa.Column("pending_extraction_id", sa.String(64)),
        sa.Column("read_state", sa.String(16), nullable=False),
    )
    op.create_index("ix_split_segments_split", "split_segments", ["tenant_id", "split_id"])
    op.create_index("ix_split_segments_state", "split_segments", ["read_state"])
    op.create_table(
        "split_corrections",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("split_id", sa.String(64), nullable=False),
        sa.Column("actor", sa.String(320), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("before", sa.Text, nullable=False),
        sa.Column("after", sa.Text, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
    )
    op.create_index("ix_split_corrections_split", "split_corrections", ["tenant_id", "split_id"])
    op.add_column("extractions", sa.Column("segment_id", sa.String(64), nullable=True))
    tables = [_marked(t) for t in TABLES]
    if dialect == "mssql":
        # The team functions pass the system user since documents_0020; created here only on an install without them.
        for statement in mssql_predicates_ddl(CHAIN, tables, column_type=_column_type, system_user=SYSTEM_ROLE):
            op.execute(statement)
    if dialect not in ("postgresql", "mssql"):
        return
    if dialect == "postgresql":
        for name in TABLES:
            op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO {ROLE}")
        for name in SYSTEM_READS:
            op.execute(f"GRANT SELECT ON {name} TO {SYSTEM_ROLE}")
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
    op.drop_column("extractions", "segment_id")
    op.drop_index("ix_split_corrections_split", table_name="split_corrections")
    op.drop_table("split_corrections")
    op.drop_index("ix_split_segments_state", table_name="split_segments")
    op.drop_index("ix_split_segments_split", table_name="split_segments")
    op.drop_table("split_segments")
    op.drop_index("ix_file_splits_file", table_name="file_splits")
    op.drop_index("ix_file_splits_status", table_name="file_splits")
    op.drop_table("file_splits")
