"""When a running write reads as lost, kept on its log row

A write still `running` after five minutes read as lost even when its operation's run limit was longer, so a slow write
that was still working looked like a dead gateway and a workflow took its error port. The claim now stores the time its
claim lasts (its start plus the operation's run limit, five minutes at least). Nullable, so existing rows keep the
five-minute rule. The downgrade drops it.

Revision ID: 20261129_0100_call_running_until
Revises: 20261125_0039_call_signed_in_as
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261129_0100_call_running_until"
down_revision = "20261125_0039_call_signed_in_as"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("gateway_calls", sa.Column("running_until", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("gateway_calls", "running_until")
