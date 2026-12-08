"""call_attempts: model_call_log and model_calls_untenanted gain attempt_of

A call sent through LiteLLM can reach the provider more than once: each attempt that failed and was retried writes a
row of outcome `retried`, whose attempt_of names the call's own row. Usage and the call list read rows whose
attempt_of is null, so a call is counted once however many attempts it took. Nullable with no default and no index, so
the column is added on both databases without rewriting the table, and dropped as plainly.

Revision ID: 20261204_0900_call_attempts
Revises: 20261126_1200_budgets_replays
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261204_0900_call_attempts"
down_revision = "20261126_1200_budgets_replays"
branch_labels = None
depends_on = None

TABLES = ("model_call_log", "model_calls_untenanted")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("attempt_of", sa.String(length=64), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        op.drop_column(table, "attempt_of")
