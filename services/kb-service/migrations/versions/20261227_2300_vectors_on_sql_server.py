"""SQL Server keeps vectors too, for search by meaning

kb_unit_vectors and kb_unit_claims are made on SQL Server, as kb_0021 and 20261227_0300_unit_claims made them on
PostgreSQL. The vector column has one width there (ops_store.dialect.MSSQL_VECTOR_WIDTH), and a narrower embedding is
filled up with zeros. No approximate index is made: a search reads the vectors in its scope. Nothing is backfilled; the
service embeds every unit with no vector.

Revision ID: 20261227_2300_mssql_vectors
Revises: 20261227_1900_unit_words
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.dialect import Vector
from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, isolation_ddl, isolation_drop_ddl

revision = "20261227_2300_mssql_vectors"
down_revision = "20261227_1900_unit_words"
branch_labels = None
depends_on = None

CHAIN = "kb"
VECTORS, CLAIMS = "kb_unit_vectors", "kb_unit_claims"


def _marked(name: str) -> sa.Table:
    return sa.Table(
        name,
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team_id", sa.String(64)),
        info={**TENANT_SCOPED, **TEAM_OWNED},
    )


def _of_unit(name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "unit_id"], ["kb_units.tenant_id", "kb_units.id"], ondelete="CASCADE", name=name
    )


def upgrade() -> None:
    if op.get_bind().dialect.name != "mssql":
        return
    op.create_table(
        VECTORS,
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("unit_id", sa.String(64), nullable=False),
        sa.Column("chunk_id", sa.String(64), nullable=False),
        sa.Column("item_id", sa.String(64), nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("width", sa.Integer, nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.Column("embedded_at", sa.DateTime(timezone=True), nullable=False),
        _of_unit("fk_kb_vector_unit"),
        sa.PrimaryKeyConstraint("tenant_id", "unit_id"),
    )
    op.create_index("ix_kb_unit_vectors_chunk", VECTORS, ["tenant_id", "chunk_id"])
    op.create_table(
        CLAIMS,
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("unit_id", sa.String(64), nullable=False),
        sa.Column("owner", sa.String(64), nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        _of_unit("fk_kb_claim_unit"),
        sa.PrimaryKeyConstraint("tenant_id", "unit_id"),
    )
    for table in (VECTORS, CLAIMS):
        for statement in isolation_ddl(_marked(table), "mssql", chain=CHAIN):
            op.execute(statement)


def downgrade() -> None:
    if op.get_bind().dialect.name != "mssql":
        return
    for table in (CLAIMS, VECTORS):
        for statement in isolation_drop_ddl(_marked(table), "mssql"):
            op.execute(statement)
        op.drop_table(table)
