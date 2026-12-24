"""A base names the app it holds documents for

kb_bases gains `app`, set when the base is made: `risk` for an AI Risk project's base, which an AI Risk manager reads
without being listed on it. Null for every other base, as every existing base starts. Runs on PostgreSQL and SQL
Server.

Revision ID: 20261223_1500_base_app
Revises: 20261223_0200_base_grants
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261223_1500_base_app"
down_revision = "20261223_0200_base_grants"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("kb_bases", sa.Column("app", sa.String(32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("kb_bases") as b:
        b.drop_column("app")
