"""A document's review date and outdated mark, and the flags people raise on it

kb_items gains the date its review is due, the date the owner was last told it passed, and who marked it outdated and
why, and who retired it. kb_item_flags holds one row per flag, held to the item's team, and one
open flag per person and document. Nothing is backfilled: a document verified before
this has no review date. Runs on PostgreSQL and SQL Server.

Revision ID: 20261224_0900_doc_trust
Revises: 20261223_0900_kb_jobs
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, isolation_ddl, isolation_drop_ddl

CHAIN = "kb"
ROLE = "ops_kb_tenant"
TABLE = "kb_item_flags"
INDEX = "ix_kb_item_flags_item"
ITEM_COLUMNS = (
    ("review_by", sa.Date()),
    ("review_due_told", sa.Date()),
    ("outdated_at", sa.DateTime(timezone=True)),
    ("outdated_by", sa.String(200)),
    ("outdated_note", sa.Text()),
    ("retired_at", sa.DateTime(timezone=True)),
    ("retired_by", sa.String(200)),
    ("retired_reason", sa.Text()),
)

revision = "20261224_0900_doc_trust"
down_revision = "20261223_0900_kb_jobs"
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
    for name, kind in ITEM_COLUMNS:
        op.add_column("kb_items", sa.Column(name, kind))
    # The documents list filters and counts by owner.
    op.create_index("ix_kb_items_owner", "kb_items", ["tenant_id", "team_id", "owner"])
    op.create_table(
        TABLE,
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("item_id", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("note", sa.Text, nullable=False),
        sa.Column("raised_by", sa.String(200), nullable=False),
        sa.Column("raised_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("resolved_by", sa.String(200)),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["tenant_id", "item_id"],
            ["kb_items.tenant_id", "kb_items.id"],
            ondelete="CASCADE",
            name="fk_kb_flag_item",
        ),
    )
    op.create_index(INDEX, TABLE, ["tenant_id", "item_id", "status"])
    # One open flag per person and document: a resolved or dismissed one does not block the next.
    op.create_index(
        "uq_kb_flag_open_person",
        TABLE,
        ["tenant_id", "item_id", "raised_by"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
        mssql_where=sa.text("status = 'open'"),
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
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_table(TABLE)
    with op.batch_alter_table("kb_items") as b:
        op.drop_index("ix_kb_items_owner", table_name="kb_items")
    for name, _ in reversed(ITEM_COLUMNS):
        b.drop_column(name)
