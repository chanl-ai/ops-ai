"""An item keeps how each of its pages was read

A query showed how each cited page was read (text, OCR or a model's description) by asking documents-service for the
reading of every cited file, one call per file on each query. The item now keeps that per page when it is indexed.
Null for items indexed before; a query asks documents-service for those until their next index. Runs on PostgreSQL and
SQL Server.

Revision ID: 20261207_1200_item_page_readers
Revises: 20261207_0900_card_step
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261207_1200_item_page_readers"
down_revision = "20261207_0900_card_step"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("kb_items", sa.Column("page_readers", sa.JSON, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("kb_items") as b:
        b.drop_column("page_readers")
