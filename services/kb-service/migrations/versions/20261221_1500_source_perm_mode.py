"""A source says whether its documents' access lists apply

kb_sources.permission_mode is `workspace` (every reader of the base reads every document; the lists are stored, not
applied) or `source` (a document is read by the people its list names). Every existing source gets `workspace`, so
nothing already searchable changes until a team turns the mode on. NOT NULL with a default: a null would make the
search condition evaluate to null and hide every document. Runs on PostgreSQL and SQL Server.

Revision ID: 20261221_1500_source_perm_mode
Revises: 20261221_0900_item_read_list
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import mssql_drop_default_ddl

revision = "20261221_1500_source_perm_mode"
down_revision = "20261221_0900_item_read_list"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "kb_sources",
        sa.Column("permission_mode", sa.String(16), nullable=False, server_default="workspace"),
    )


def downgrade() -> None:
    # SQL Server refuses to drop a column that holds a default; the helper drops one only if it is there.
    if op.get_context().dialect.name == "mssql":
        op.execute(mssql_drop_default_ddl("kb_sources", "permission_mode"))
    with op.batch_alter_table("kb_sources") as b:
        b.drop_column("permission_mode")
