"""A risk project's AI inventory fields: provider, model and version

The AI inventory lists a team's risk projects with the system each one stands for, so a project gains who makes the
system, which of their models or products it is and the version in use. All three are optional, so every project saved
before them keeps its row and lists them empty. The inventory filters on kind and provider, so each gets an index after
the tenant and team, as the residual has. The columns and indexes are the same on PostgreSQL and SQL Server, whose
golden DDL (deploy/database/golden/mssql/05-platform.sql) holds them. Downgrade drops them.

Revision ID: 20261215_0200_risk_inventory
Revises: 20261215_0100_risk_delete
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261215_0200_risk_inventory"
down_revision = "20261215_0100_risk_delete"
branch_labels = None
depends_on = None

TABLE = "risk_projects"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("provider", sa.String(80)))
    op.add_column(TABLE, sa.Column("model", sa.String(120)))
    op.add_column(TABLE, sa.Column("version", sa.String(40)))
    op.create_index("ix_risk_projects_kind", TABLE, ["tenant_id", "team_id", "kind"])
    op.create_index("ix_risk_projects_provider", TABLE, ["tenant_id", "team_id", "provider"])


def downgrade() -> None:
    op.drop_index("ix_risk_projects_provider", table_name=TABLE)
    op.drop_index("ix_risk_projects_kind", table_name=TABLE)
    op.drop_column(TABLE, "version")
    op.drop_column(TABLE, "model")
    op.drop_column(TABLE, "provider")
