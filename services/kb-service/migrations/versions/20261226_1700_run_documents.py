"""a sync run keeps which documents it added, updated and removed

Revision ID: 20261226_1700_run_documents
Revises: 20261225_2132_source_file_writer

A run held counts only, so nobody could see which documents a sync touched. Runs written before this have none and are
shown with their counts. Nullable with no default.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226_1700_run_documents"
down_revision = "20261225_2132_source_file_writer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("kb_runs", sa.Column("documents", sa.JSON, nullable=True))


def downgrade() -> None:
    op.drop_column("kb_runs", "documents")
