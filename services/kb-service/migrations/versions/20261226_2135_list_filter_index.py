"""An index for each column the source and run lists filter on

The sources list filters by type and status and a source's runs by status (ops_store.listing.list_page). None had an
index leading with it after the tenant and team. The downgrade drops them.

Revision ID: 20261226_2135_list_filter_index
Revises: 20261226_2040_chunk_page_end
"""

from __future__ import annotations

from alembic import op

revision = "20261226_2135_list_filter_index"
down_revision = "20261226_2040_chunk_page_end"
branch_labels = None
depends_on = None

FILTERED = {
    "kb_sources": ("type", "status"),
    "kb_runs": ("status",),
}


def upgrade() -> None:
    for table, columns in FILTERED.items():
        for column in columns:
            op.create_index(f"ix_{table}_{column}", table, ["tenant_id", "team_id", column])


def downgrade() -> None:
    for table, columns in reversed(FILTERED.items()):
        for column in reversed(columns):
            op.drop_index(f"ix_{table}_{column}", table_name=table)
