"""The platform's tenant role may delete a risk project

A team admin deletes a risk project (DELETE /v1/risk/projects/{id}), so the runtime role that reads and writes
`risk_projects` on PostgreSQL needs DELETE beside the SELECT, INSERT and UPDATE the table's migration granted. The
team policy still limits a delete to the acting team's rows. SQL Server's runtime role is granted DELETE in
deploy/database/golden/mssql/grants.sql already. Downgrade takes the right back.

Revision ID: 20261215_0100_risk_delete
Revises: 20261213_2000_risk_projects
"""

from __future__ import annotations

from alembic import op

revision = "20261215_0100_risk_delete"
down_revision = "20261213_2000_risk_projects"
branch_labels = None
depends_on = None

TENANT = "ops_platform_tenant"
TABLE = "risk_projects"


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"GRANT DELETE ON {TABLE} TO {TENANT}")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"REVOKE DELETE ON {TABLE} FROM {TENANT}")
