"""The words each index unit is found by

kb_unit_words holds one row per unit and word, so a word search reads the same table on PostgreSQL and SQL Server. Its
foreign key carries the team, so a word row cannot name another team than its unit's. Units stored before this have a
null word_language until the service's word fill splits them.

uq_kb_units_team and ix_kb_units_unsplit are built on kb_units inside the upgrade and hold its writes meanwhile. Neither
can be built before it: the second is on a column this step adds. docs/deploy/upgrade.md says so.

Revision ID: 20261227_1900_unit_words
Revises: 20261227_0300_unit_claims
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, isolation_ddl, isolation_drop_ddl

revision = "20261227_1900_unit_words"
down_revision = "20261227_0300_unit_claims"
branch_labels = None
depends_on = None

CHAIN = "kb"
ROLE = "ops_kb_tenant"
TABLE = "kb_unit_words"
COUNTS = ["in_heading", "in_text"]
UNSPLIT = sa.text("word_language IS NULL")


def _marked() -> sa.Table:
    return sa.Table(
        TABLE,
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team_id", sa.String(64)),
        info={**TENANT_SCOPED, **TEAM_OWNED},
    )


def upgrade() -> None:
    op.add_column("kb_units", sa.Column("word_language", sa.String(32)))
    op.create_unique_constraint("uq_kb_units_team", "kb_units", ["tenant_id", "team_id", "id"])
    op.create_index(
        "ix_kb_units_unsplit",
        "kb_units",
        ["tenant_id", "id"],
        postgresql_include=["team_id"],
        mssql_include=["team_id"],
        postgresql_where=UNSPLIT,
        mssql_where=UNSPLIT,
    )
    op.create_table(
        TABLE,
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("unit_id", sa.String(64), nullable=False),
        sa.Column("word", sa.String(200), nullable=False),
        sa.Column("in_heading", sa.Integer, nullable=False),
        sa.Column("in_text", sa.Integer, nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "team_id", "unit_id"],
            ["kb_units.tenant_id", "kb_units.team_id", "kb_units.id"],
            ondelete="CASCADE",
            name="fk_kb_word_unit",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "unit_id", "word"),
    )
    op.create_index(
        "ix_kb_unit_words_word",
        TABLE,
        ["tenant_id", "word", "team_id", "unit_id"],
        postgresql_include=COUNTS,
        mssql_include=COUNTS,
    )
    dialect = op.get_bind().dialect.name
    if dialect not in ("postgresql", "mssql"):
        return
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO {ROLE}")
    for statement in isolation_ddl(_marked(), dialect, chain=CHAIN):
        op.execute(statement)


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_drop_ddl(_marked(), dialect):
            op.execute(statement)
    op.drop_table(TABLE)
    op.drop_index("ix_kb_units_unsplit", table_name="kb_units")
    op.drop_constraint("uq_kb_units_team", "kb_units", type_="unique")
    op.drop_column("kb_units", "word_language")
