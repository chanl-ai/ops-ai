"""A claim on an index unit has no foreign key to the unit, and cards whose document is gone are deleted

With the key, a pass claiming units locked them and a delete of the units locked their claims, so the two could each
wait for the other. A claim runs out within minutes: one whose unit went is cleared by the next pass that claims.

A document's card has no foreign key either, and deleting a source left its documents' cards behind.

Revision ID: 20261228_0900_claims_no_key
Revises: 20261227_2300_mssql_vectors
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, backfill_ddl

revision = "20261228_0900_claims_no_key"
down_revision = "20261227_2300_mssql_vectors"
branch_labels = None
depends_on = None

CHAIN, TABLE, KEY = "kb", "kb_unit_claims", "fk_kb_claim_unit"

ORPHANS = """
DELETE FROM kb_item_cards WHERE NOT EXISTS (
    SELECT 1 FROM kb_items i WHERE i.tenant_id = kb_item_cards.tenant_id AND i.id = kb_item_cards.item_id
)
"""


def _policed(name: str) -> sa.Table:
    return sa.Table(
        name,
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team_id", sa.String(64)),
        info={**TENANT_SCOPED, **TEAM_OWNED},
    )


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect not in ("postgresql", "mssql"):
        return
    op.drop_constraint(KEY, TABLE, type_="foreignkey")
    # Past both tables' isolation: with the documents hidden, every card would look like one whose document is gone.
    before, after = backfill_ddl([_policed("kb_item_cards"), _policed("kb_items")], dialect, chain=CHAIN)
    for statement in [*before, ORPHANS, *after]:
        op.execute(statement)


def downgrade() -> None:
    if op.get_bind().dialect.name not in ("postgresql", "mssql"):
        return
    # A claim may name a unit that went, which the key refuses. A cleared claim costs at most one vector made twice.
    op.execute(sa.text(f"TRUNCATE TABLE {TABLE}"))
    op.create_foreign_key(KEY, TABLE, "kb_units", ["tenant_id", "unit_id"], ["tenant_id", "id"], ondelete="CASCADE")
