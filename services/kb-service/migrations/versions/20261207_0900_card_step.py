"""The document card becomes its own AI step

A source wrote a card for each document whenever any of its AI steps was approved. The card is now the `card` step,
chosen and approved like the others. A source with an approved AI step gains `card` among its chosen and approved
steps, so every source that wrote cards keeps writing them. The card changes no piece, so nothing is split again.
One UPDATE per database, so the offline upgrade SQL fills the same rows. Runs on PostgreSQL and SQL Server.

Revision ID: 20261207_0900_card_step
Revises: 20261206_1100_item_cards
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, backfill_ddl

revision = "20261207_0900_card_step"
down_revision = "20261206_1100_item_cards"
branch_labels = None
depends_on = None

CHAIN = "kb"

_SOURCES = sa.Table(
    "kb_sources",
    sa.MetaData(),
    sa.Column("tenant_id", sa.String(64)),
    sa.Column("team_id", sa.String(64)),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

# The steps that wrote a card when approved, before the card had a step of its own, frozen here.
_PG_DOC = "CAST(settings AS JSONB)"
_PG_STEPS = f"({_PG_DOC} #> '{{ingest,strategies}}')"
_PG_APPROVED = f"({_PG_DOC} #> '{{ingest,approval,approvedSteps}}')"
_PG_UP = (
    "UPDATE kb_sources SET settings = CAST(jsonb_set(jsonb_set("
    f"{_PG_DOC}, '{{ingest,strategies}}', {_PG_STEPS} || '[\"card\"]'), "
    f"'{{ingest,approval,approvedSteps}}', {_PG_APPROVED} || '[\"card\"]') AS JSON) "
    f"WHERE {_PG_DOC} #>> '{{ingest,approval,status}}' = 'approved' "
    f"AND jsonb_exists_any({_PG_APPROVED}, ARRAY['topic', 'faq', 'faq_pairs']) "
    f"AND NOT jsonb_exists({_PG_STEPS}, 'card')"
)
_PG_DOWN = (
    "UPDATE kb_sources SET settings = CAST(jsonb_set(jsonb_set("
    f"{_PG_DOC}, '{{ingest,strategies}}', {_PG_STEPS} - 'card'), "
    f"'{{ingest,approval,approvedSteps}}', COALESCE({_PG_APPROVED}, CAST('[]' AS JSONB)) - 'card') AS JSON) "
    f"WHERE jsonb_exists({_PG_STEPS}, 'card')"
)
_MS_UP = (
    "UPDATE kb_sources SET settings = JSON_MODIFY(JSON_MODIFY(settings, "
    "'append $.ingest.strategies', 'card'), 'append $.ingest.approval.approvedSteps', 'card') "
    "WHERE ISJSON(settings) = 1 AND JSON_VALUE(settings, '$.ingest.approval.status') = 'approved' "
    "AND EXISTS (SELECT 1 FROM OPENJSON(settings, '$.ingest.approval.approvedSteps') "
    "WHERE value IN ('topic', 'faq', 'faq_pairs')) "
    "AND NOT EXISTS (SELECT 1 FROM OPENJSON(settings, '$.ingest.strategies') WHERE value = 'card')"
)


def _ms_without_card(path: str) -> str:
    return (
        "JSON_QUERY(COALESCE((SELECT '[' + STRING_AGG('\"' + value + '\"', ',') WITHIN GROUP "
        f"(ORDER BY CAST([key] AS INT)) + ']' FROM OPENJSON(settings, '{path}') WHERE value <> 'card'), '[]'))"
    )


_MS_DOWN = (
    "UPDATE kb_sources SET settings = JSON_MODIFY(JSON_MODIFY(settings, "
    f"'$.ingest.strategies', {_ms_without_card('$.ingest.strategies')}), "
    f"'$.ingest.approval.approvedSteps', {_ms_without_card('$.ingest.approval.approvedSteps')}) "
    "WHERE ISJSON(settings) = 1 "
    "AND EXISTS (SELECT 1 FROM OPENJSON(settings, '$.ingest.strategies') WHERE value = 'card')"
)


def _rewrite(pg: str, ms: str) -> None:
    dialect = op.get_bind().dialect.name
    if dialect not in ("postgresql", "mssql"):
        return
    # The migrate login rewrites every tenant's sources, past each source's isolation.
    before, after = backfill_ddl([_SOURCES], dialect, chain=CHAIN)
    for statement in [*before, pg if dialect == "postgresql" else ms, *after]:
        op.execute(statement)


def upgrade() -> None:
    _rewrite(_PG_UP, _MS_UP)


def downgrade() -> None:
    _rewrite(_PG_DOWN, _MS_DOWN)
