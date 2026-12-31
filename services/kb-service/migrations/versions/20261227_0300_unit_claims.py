"""A claim on the index units a process is embedding

kb_unit_claims holds one row per unit whose embedding was asked for and not stored yet, with the pass that asked and
when its claim runs out, so two processes never pay for the vector of one unit. PostgreSQL only, as the vectors are.
Nothing is backfilled: a unit with no claim is free.

Revision ID: 20261227_0300_unit_claims
Revises: 20261226_2135_list_filter_index
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, isolation_ddl, isolation_drop_ddl

revision = "20261227_0300_unit_claims"
down_revision = "20261226_2135_list_filter_index"
branch_labels = None
depends_on = None

CHAIN = "kb"
ROLE = "ops_kb_tenant"
TABLE = "kb_unit_claims"


def _marked() -> sa.Table:
    return sa.Table(
        TABLE,
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team_id", sa.String(64)),
        info={**TENANT_SCOPED, **TEAM_OWNED},
    )


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.create_table(
        TABLE,
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("unit_id", sa.String(64), nullable=False),
        sa.Column("owner", sa.String(64), nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "unit_id"],
            ["kb_units.tenant_id", "kb_units.id"],
            ondelete="CASCADE",
            name="fk_kb_claim_unit",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "unit_id"),
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO {ROLE}")
    for statement in isolation_ddl(_marked(), "postgresql", chain=CHAIN):
        op.execute(statement)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for statement in isolation_drop_ddl(_marked(), "postgresql"):
        op.execute(statement)
    op.drop_table(TABLE)
