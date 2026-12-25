"""A source keeps who may read its documents

kb_sources gains `access`, the setting that says who reads a source's documents. Only `team` exists: everyone on the
team that uses a base reads all of the base's documents. Existing sources take `team`, which is how search already
reads them. Runs on PostgreSQL and SQL Server.

Revision ID: 20261222_0900_source_access
Revises: 20261220_0400_item_reading_run
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import mssql_drop_default_ddl

revision = "20261222_0900_source_access"
down_revision = "20261220_0400_item_reading_run"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("kb_sources", sa.Column("access", sa.String(16), nullable=False, server_default="team"))


def downgrade() -> None:
    # SQL Server refuses to drop a column that holds a default; the helper drops one only if it is there.
    if op.get_context().dialect.name == "mssql":
        op.execute(mssql_drop_default_ddl("kb_sources", "access"))
    with op.batch_alter_table("kb_sources") as b:
        b.drop_column("access")
