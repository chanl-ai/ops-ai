"""A reading left as text counts its tries at being drawn again

A Word file or deck whose drawing failed is drawn again on a later ask. These columns hold how often that was tried,
when last, and whether the converter refused the file for good, so the finished reading itself is not changed until
a drawing is made. Null on every other reading. Runs on PostgreSQL and SQL Server.

Revision ID: documents_0024
Revises: 20261204_0304_structured_extract
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "documents_0024"
down_revision = "20261204_0304_structured_extract"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("documents_readings", sa.Column("redraw_tries", sa.Integer, nullable=True))
    op.add_column("documents_readings", sa.Column("redrawn_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("documents_readings", sa.Column("redraw_stopped", sa.Boolean, nullable=True))


def downgrade() -> None:
    op.drop_column("documents_readings", "redraw_stopped")
    op.drop_column("documents_readings", "redrawn_at")
    op.drop_column("documents_readings", "redraw_tries")
