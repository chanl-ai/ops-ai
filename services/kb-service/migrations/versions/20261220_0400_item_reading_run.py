"""An item keeps the run that counted it as reading

A reading that ended after its sync left the run's counts at Reading 1, Failed 0. The run that marked the item reading
is now kept on it, so the late outcome moves the count on that run and on no other. Null for items never left reading,
and for those left reading before this column: they settle without moving a count. Runs on PostgreSQL and SQL Server.

Revision ID: 20261220_0400_item_reading_run
Revises: 20261207_1300_card_digest
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261220_0400_item_reading_run"
down_revision = "20261207_1300_card_digest"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("kb_items", sa.Column("reading_run", sa.String(64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("kb_items") as b:
        b.drop_column("reading_run")
