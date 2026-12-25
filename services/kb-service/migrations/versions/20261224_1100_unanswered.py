"""The questions a base could not answer

kb_unanswered holds one row per base and masked question. A row expires 90 days after it was last asked (the daily
job). Runs on PostgreSQL and SQL Server.

Revision ID: 20261224_1100_unanswered
Revises: 20261224_1000_doc_last_used
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, isolation_ddl, isolation_drop_ddl

CHAIN = "kb"
ROLE = "ops_kb_tenant"
TABLE = "kb_unanswered"

revision = "20261224_1100_unanswered"
down_revision = "20261224_1000_doc_last_used"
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
    at = sa.DateTime(timezone=True)
    op.create_table(
        TABLE,
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("kb_id", sa.String(64), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("reasons", sa.JSON, nullable=False),
        sa.Column("cited", sa.JSON, nullable=False),
        sa.Column("events", sa.JSON, nullable=False),
        sa.Column("asked", sa.Integer, nullable=False),
        sa.Column("first_asked_at", at, nullable=False),
        sa.Column("last_asked_at", at, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("assignee", sa.String(200)),
        sa.Column("solved_by", sa.String(200)),
        sa.Column("solved_at", at),
        sa.Column("fixed_item_id", sa.String(64)),
        sa.UniqueConstraint("tenant_id", "kb_id", "key", name="uq_kb_unanswered_key"),
    )
    op.create_index("ix_kb_unanswered_list", TABLE, ["tenant_id", "kb_id", "status", "last_asked_at"])
    op.create_index("ix_kb_unanswered_expiry", TABLE, ["tenant_id", "last_asked_at"])
    # The list filters on each of these.
    for column in ("status", "kind", "assignee"):
        op.create_index(f"ix_kb_unanswered_{column}", TABLE, ["tenant_id", "team_id", column])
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
