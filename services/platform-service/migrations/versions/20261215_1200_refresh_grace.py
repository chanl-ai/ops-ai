"""The previous refresh token stays accepted for a short window after a rotation

`sessions.prev_refresh_hash` holds the hash a rotation replaced and `rotated_at` the time of that rotation, so a
renewal whose reply never reached the page (it unloaded first) can be retried with the spent token, until the window
after the rotation ends, instead of ending the session. Both are null on a session that has not rotated since this
migration, which the window treats as no previous token. There is no unique index on the previous hash: SQL Server
lets a unique index hold one null row only, and a token is never looked up by it alone.

Downgrade drops both columns; a spent token is then refused at once, as before.

Revision ID: 20261215_1200_refresh_grace
Revises: 20261213_2000_risk_projects
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261215_1200_refresh_grace"
down_revision = "20261213_2000_risk_projects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("prev_refresh_hash", sa.String(64)))
    op.add_column("sessions", sa.Column("rotated_at", sa.String(40)))


def downgrade() -> None:
    op.drop_column("sessions", "rotated_at")
    op.drop_column("sessions", "prev_refresh_hash")
