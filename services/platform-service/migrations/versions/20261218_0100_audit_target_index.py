"""An index on audit entries by target

A risk project's evidence file reads every entry about one record (target kind and id). Without this index that
read scans the tenant's whole log on each download. Downgrade drops the index; the read still works, slower.

Revision ID: 20261218_0100_audit_target_index
Revises: 20261215_0300_risk_assessments
"""

from __future__ import annotations

from alembic import op

revision = "20261218_0100_audit_target_index"
down_revision = "20261215_0300_risk_assessments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_audit_entries_target", "audit_entries", ["tenant_id", "target_kind", "target_id", "at"])


def downgrade() -> None:
    op.drop_index("ix_audit_entries_target", table_name="audit_entries")
