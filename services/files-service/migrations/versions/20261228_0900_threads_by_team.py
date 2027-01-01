# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A chat's item numbers are kept apart by team.

The key that keeps them apart spanned teams, while a save sees only its own team's rows: a person with a chat numbered
in one team could not make an item naming it in another.

Going back numbers each person's items of a chat as one row again, oldest first, so the narrower key can be made."""

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, backfill_ddl, team_owned

revision = "20261228_0900_threads_by_team"
down_revision = "20261227_0900_written_rows"
branch_labels = None
depends_on = None

CHAIN = "files"
KEY = "uq_written_threads_number"


def _rekey(columns: list[str]) -> None:
    with op.batch_alter_table("written_threads") as b:
        b.drop_constraint(KEY, type_="unique")
        b.create_unique_constraint(KEY, columns)


def upgrade() -> None:
    _rekey(["tenant_id", "team", "thread_id", "maker_id", "number"])


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    columns = (sa.Column("tenant_id", sa.String(64)), sa.Column("team", sa.String(64)))
    table = sa.Table("written_threads", sa.MetaData(), *columns, info={**TENANT_SCOPED, **team_owned("team")})
    # The rows of every tenant and team are numbered, so their policies are set aside for this transaction.
    before, after = backfill_ddl([table], dialect, chain=CHAIN, kind="team")
    for statement in before:
        op.execute(statement)
    mine = "o.tenant_id = written_threads.tenant_id AND o.thread_id = written_threads.thread_id"
    mine += " AND o.maker_id = written_threads.maker_id"
    earlier = "o.created_at < written_threads.created_at"
    earlier += " OR (o.created_at = written_threads.created_at AND o.item_id <= written_threads.item_id)"
    with op.batch_alter_table("written_threads") as b:
        b.drop_constraint(KEY, type_="unique")
    count = f"SELECT COUNT(*) FROM written_threads o WHERE {mine} AND ({earlier})"
    op.execute(f"UPDATE written_threads SET number = ({count})")
    with op.batch_alter_table("written_threads") as b:
        b.create_unique_constraint(KEY, ["tenant_id", "thread_id", "maker_id", "number"])
    for statement in after:
        op.execute(statement)
