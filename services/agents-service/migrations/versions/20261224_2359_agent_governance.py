"""registry_agents carry who answers for an agent and the class of data a builder declared for it

Revision ID: 20261224_2359_agent_governance
Revises: 20261224_0300_eval_runs_delete

`owner_email` and `sponsor_email` name the people who answer for the agent, and `declared_data_class` the class of data
a builder set. They belong to the agent, not to a version, so a change to one saves no version. All three are nullable
with no default and no backfill: null on every agent made before reads as not set. The tenant role's grant is on the
whole table; the system role's names its columns (0107) and does not gain these. The downgrade drops the columns and
what they hold. Runs on PostgreSQL and SQL Server.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261224_2359_agent_governance"
down_revision = "20261224_0300_eval_runs_delete"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("registry_agents") as b:
        b.add_column(sa.Column("owner_email", sa.String(200), nullable=True))
        b.add_column(sa.Column("sponsor_email", sa.String(200), nullable=True))
        b.add_column(sa.Column("declared_data_class", sa.String(16), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("registry_agents") as b:
        for name in ("declared_data_class", "sponsor_email", "owner_email"):
            b.drop_column(name)
