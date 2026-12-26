"""a chunk keeps the last page its text reaches

Revision ID: 20261226_2040_chunk_page_end
Revises: 20261226_1700_run_documents

A chunk held the page it starts on only, so a fact on its second page was cited to the first. Chunks stored before this
have none and are cited by their first page until their document is next rebuilt. Nullable with no default.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226_2040_chunk_page_end"
down_revision = "20261226_1700_run_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("kb_chunks", sa.Column("page_end", sa.Integer, nullable=True))


def downgrade() -> None:
    op.drop_column("kb_chunks", "page_end")
