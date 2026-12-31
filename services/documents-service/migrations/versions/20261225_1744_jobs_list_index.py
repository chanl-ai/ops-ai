"""Indexes for the jobs list's order: a team's readings, extractions and splits by the time they were asked for

The jobs list pages each table newest first within the team, and every page read the whole table. Each index leads
with the tenant and team; an extraction's and a split's id ends theirs, since it orders equal times. Runs on
PostgreSQL and SQL Server.

Revision ID: 20261225_1744_jobs_list_index
Revises: 20261228_1338_documents_exports
"""

from __future__ import annotations

from alembic import op

revision = "20261225_1744_jobs_list_index"
down_revision = "20261228_1338_documents_exports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_documents_readings_team_created", "documents_readings", ["tenant_id", "team", "created_at"])
    op.create_index("ix_extractions_team_asked", "extractions", ["tenant_id", "team", "asked_at", "id"])
    op.create_index("ix_file_splits_team_asked", "file_splits", ["tenant_id", "team", "asked_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_file_splits_team_asked", table_name="file_splits")
    op.drop_index("ix_extractions_team_asked", table_name="extractions")
    op.drop_index("ix_documents_readings_team_created", table_name="documents_readings")
