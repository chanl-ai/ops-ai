"""Indexes for the team risk register's filters and sorts

The register lists a team's risks filtered by category, origin or owner and sorted by title or due date. Each of those
columns gets an index that leads with it after the tenant and team, so a list stays an index read as the register
grows. Downgrade drops the indexes; the lists still work, slower.

Revision ID: 20261223_1600_risk_list_index
Revises: 20261223_0100_contributor_role
"""

from __future__ import annotations

from alembic import op

revision = "20261223_1600_risk_list_index"
down_revision = "20261223_0100_contributor_role"
branch_labels = None
depends_on = None

COLUMNS = ("title", "category", "due_on", "origin", "owner_user_id")


def upgrade() -> None:
    for column in COLUMNS:
        op.create_index(f"ix_risk_entries_list_{column}", "risk_entries", ["tenant_id", "team_id", column])


def downgrade() -> None:
    for column in COLUMNS:
        op.drop_index(f"ix_risk_entries_list_{column}", table_name="risk_entries")
