"""Cached rerank scores

The reranker's decimals differ run to run for the same question over the same piece, which could change the first
piece returned and cost a model call each time. Scores are kept by question digest, piece digest and model, held to the
tenant, and deleted after 30 days by the knowledge schedule. Runs on PostgreSQL and SQL Server.

Revision ID: 20261206_1000_rerank_scores
Revises: 20261202_2100_base_pages_source
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, isolation_ddl, isolation_drop_ddl

CHAIN = "kb"
ROLE = "ops_kb_tenant"
TABLE = "kb_rerank_scores"

revision = "20261206_1000_rerank_scores"
down_revision = "20261202_2100_base_pages_source"
branch_labels = None
depends_on = None


def _marked() -> sa.Table:
    return sa.Table(TABLE, sa.MetaData(), sa.Column("tenant_id", sa.String(64)), info=TENANT_SCOPED)


def upgrade() -> None:
    op.create_table(
        "kb_rerank_scores",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("question_digest", sa.String(64), primary_key=True),
        sa.Column("model", sa.String(100), primary_key=True),
        sa.Column("piece_digest", sa.String(64), primary_key=True),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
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
    op.drop_table("kb_rerank_scores")
