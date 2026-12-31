"""a source keeps who wrote each file written into it

Revision ID: 20261225_2132_source_file_writer
Revises: 20261224_1100_unanswered

A document's owner is its source's, so it does not say who typed a page. Files written before this have no
writer and are shown without one. Nullable with no default, as `file_names` is.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261225_2132_source_file_writer"
down_revision = "20261224_1100_unanswered"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("kb_sources", sa.Column("file_writers", sa.JSON, nullable=True))


def downgrade() -> None:
    op.drop_column("kb_sources", "file_writers")
