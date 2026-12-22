"""An item keeps the access list its source gave while the item waits for its reading

A page read late (documents-service busy, or down) is indexed by a later event, when the fetch that carried the page's
access list is over. The list is now kept on the item until its version is written, so the version carries it and the
page is never open to every reader in between. Null when the source gave none, and for items already waiting before
this column. Runs on PostgreSQL and SQL Server.

Revision ID: 20261221_0900_item_read_list
Revises: 20261220_0400_item_reading_run
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261221_0900_item_read_list"
down_revision = "20261220_0400_item_reading_run"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("kb_items", sa.Column("reading_allowed", sa.JSON, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("kb_items") as b:
        b.drop_column("reading_allowed")
