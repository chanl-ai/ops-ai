"""A run started from a chat remembers that chat, and the skill step that made the call

Revision ID: 20261225_2200_runs_chat
Revises: 20261224_2359_agent_governance

Two nullable columns on engine_runs, written with the run: `chat_id` (the main conversation's thread) and `chat_step`
(the id of the attempt at a skill step that made the call). A filtered index finds a chat's runs. Runs from before have
neither and are not listed for any chat; nothing is backfilled. Plain strings and a filtered index, the same on
PostgreSQL and SQL Server.

Rollback: a build without these columns runs on this schema. The skill record a chat keeps gains `attemptId` while its
step starts a workflow, and an older build refuses a record with a key it does not know, so it cannot open such a chat
until the skill has left that step.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261225_2200_runs_chat"
down_revision = "20261224_2359_agent_governance"
branch_labels = None
depends_on = None

CHAIN = "agents"
FROM_A_CHAT = sa.text("chat_id IS NOT NULL")


def upgrade() -> None:
    op.add_column("engine_runs", sa.Column("chat_id", sa.String(64), nullable=True))
    op.add_column("engine_runs", sa.Column("chat_step", sa.String(200), nullable=True))
    op.create_index(
        "ix_engine_runs_chat",
        "engine_runs",
        ["tenant_id", "chat_id"],
        postgresql_where=FROM_A_CHAT,
        mssql_where=FROM_A_CHAT,
    )


def downgrade() -> None:
    op.drop_index("ix_engine_runs_chat", table_name="engine_runs")
    op.drop_column("engine_runs", "chat_step")
    op.drop_column("engine_runs", "chat_id")
