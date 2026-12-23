"""connection_delete: the tenant role may delete a provider connection

Connections could be added and re-pointed but not deleted, so ops_models_tenant held SELECT, INSERT and UPDATE on
provider_connections (20261128_0015). The row policy already holds a delete to the caller's tenant. On SQL Server the
runtime user's grant (deploy/database/golden/mssql/grants.sql) includes DELETE, so nothing changes there.

Revision ID: 20261223_1500_connection_delete
Revises: 20261204_0900_call_attempts
"""

from __future__ import annotations

from alembic import op

revision = "20261223_1500_connection_delete"
down_revision = "20261204_0900_call_attempts"
branch_labels = None
depends_on = None

ROLE = "ops_models_tenant"


def upgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute(f"GRANT DELETE ON provider_connections TO {ROLE}")


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute(f"REVOKE DELETE ON provider_connections FROM {ROLE}")
