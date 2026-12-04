"""A knowledge base names its pages source by id

Add a page found a base's pages source by the name "<base> pages", so a renamed base made a second one and deleting it
left the first behind, and a source added from Sources under that name was taken for the base's own. The base now
records the source's id. A base that already has one keeps it: the source attached to it under its current name in the
Pages collection, which is what Add a page made. Runs on PostgreSQL and SQL Server.

Revision ID: 20261202_2100_base_pages_source
Revises: 20261127_1200_item_rendition
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261202_2100_base_pages_source"
down_revision = "20261127_1200_item_rendition"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("kb_bases", sa.Column("pages_source_id", sa.String(64), nullable=True))
    join = "+" if op.get_bind().dialect.name == "mssql" else "||"
    op.execute(
        f"""
        UPDATE kb_bases SET pages_source_id = (
            SELECT MIN(s.id) FROM kb_base_sources l
            JOIN kb_sources s ON s.tenant_id = l.tenant_id AND s.id = l.source_id
            WHERE l.tenant_id = kb_bases.tenant_id AND l.kb_id = kb_bases.id
              AND s.collection = 'Pages' AND s.name = kb_bases.name {join} ' pages'
        )
        """
    )


def downgrade() -> None:
    with op.batch_alter_table("kb_bases") as b:
        b.drop_column("pages_source_id")
