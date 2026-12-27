"""A document card names the text it was written for

A card was served only for the item version it was written under, so a new version with the same words (a re-exported
file under new settings) showed no card until the model wrote the same card again. The card now keeps the item's
content digest and is served while the item's text is the same. Each existing card is given its item's digest when it
was written for the item's current version; a card of an earlier version stays null, is matched by version as before,
and is replaced on the item's next card. Runs on PostgreSQL and SQL Server.

Revision ID: 20261207_1300_card_digest
Revises: 20261207_1200_item_page_readers
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, backfill_ddl

revision = "20261207_1300_card_digest"
down_revision = "20261207_1200_item_page_readers"
branch_labels = None
depends_on = None

CHAIN = "kb"


def _policed(name: str) -> sa.Table:
    return sa.Table(
        name,
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team_id", sa.String(64)),
        info={**TENANT_SCOPED, **TEAM_OWNED},
    )


_BACKFILL = """
UPDATE kb_item_cards SET content_digest = (
    SELECT i.content_digest FROM kb_items i
    WHERE i.tenant_id = kb_item_cards.tenant_id AND i.id = kb_item_cards.item_id AND i.version = kb_item_cards.version
)
"""


def upgrade() -> None:
    op.add_column("kb_item_cards", sa.Column("content_digest", sa.String(80), nullable=True))
    dialect = op.get_bind().dialect.name
    if dialect not in ("postgresql", "mssql"):
        return
    # The migrate login gives every tenant's cards their item's digest, past both tables' isolation.
    before, after = backfill_ddl([_policed("kb_item_cards"), _policed("kb_items")], dialect, chain=CHAIN)
    for statement in [*before, _BACKFILL, *after]:
        op.execute(statement)


def downgrade() -> None:
    with op.batch_alter_table("kb_item_cards") as b:
        b.drop_column("content_digest")
