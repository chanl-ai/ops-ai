"""A base is open to its whole team

The database refuses any `access_mode` but `all`: files, agents and documents do not check a base's list of people, so
a base limited by a direct write would look closed and still be read through them. A base already limited stops the
upgrade, because opening it is for its owner to decide. Runs on PostgreSQL and SQL Server.

Revision ID: 20261224_2100_base_access_all
Revises: 20261223_1500_base_app
"""

from __future__ import annotations

from alembic import op

CHECK = "ck_kb_bases_access_mode"

revision = "20261224_2100_base_access_all"
down_revision = "20261223_1500_base_app"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("kb_bases") as b:
        b.create_check_constraint(CHECK, "access_mode = 'all'")


def downgrade() -> None:
    with op.batch_alter_table("kb_bases") as b:
        b.drop_constraint(CHECK, type_="check")
