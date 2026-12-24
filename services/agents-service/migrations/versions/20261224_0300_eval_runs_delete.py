"""eval_runs: the runtime may delete the runs of a discarded draft

Revision ID: 20261224_0300_eval_runs_delete
Revises: 20261127_0900_batch_groups

DELETE /v1/agents/{id}/draft removes the dropped versions' eval runs, so they do not show against the next draft saved
under the same number. The table's team policy covers a delete, and a run is still never changed: there is no UPDATE
grant. On SQL Server the runtime user's grants come from deploy/database/mssql.py, not from a migration.
"""

from __future__ import annotations

from alembic import op

revision = "20261224_0300_eval_runs_delete"
down_revision = "20261127_0900_batch_groups"
branch_labels = None
depends_on = None

TENANT_ROLE = "ops_runtime_tenant"


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(f"GRANT DELETE ON eval_runs TO {TENANT_ROLE}")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(f"REVOKE DELETE ON eval_runs FROM {TENANT_ROLE}")
