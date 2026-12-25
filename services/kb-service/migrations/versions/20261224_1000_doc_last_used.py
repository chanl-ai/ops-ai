"""When a search last returned each document, and since when each team has been counted

kb_items gains the last time a search returned the document. kb_usage_since holds one row per team: when its
first search was recorded. A document is Unused only once both its team's counting and the document itself are
90 days old. Nothing is backfilled. Runs on PostgreSQL and SQL Server.

Revision ID: 20261224_1000_doc_last_used
Revises: 20261224_0900_doc_trust
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, isolation_ddl, isolation_drop_ddl

CHAIN = "kb"
ROLE = "ops_kb_tenant"
TABLE = "kb_usage_since"

revision = "20261224_1000_doc_last_used"
down_revision = "20261224_0900_doc_trust"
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
    op.add_column("kb_items", sa.Column("last_used_at", sa.DateTime(timezone=True)))
    op.create_table(
        TABLE,
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("team_id", sa.String(64), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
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
    with op.batch_alter_table("kb_items") as b:
        b.drop_column("last_used_at")
