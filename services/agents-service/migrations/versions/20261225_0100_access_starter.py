"""A tool access request that can still be applied no longer runs as its asker

Revision ID: 20261225_0100_access_starter
Revises: 20261224_0300_eval_runs_delete

The run of tool_access.requested lives in the deciding team, where the asker may be no member, so its apply step was
refused a token for them there. A new run takes the event as its starter. A run that started before carries the asker,
and a waiting one takes the event too, so its decision applies. One that already failed with its decision not applied
also takes the event, but that applies nothing: a retry from the failed step is refused, as it carries no approval.
A request decided before the upgrade and not applied stays "Requested" until an admin revokes it; the asker can then ask
again. The payload still says who asked. Any other finished run keeps what it recorded. Runs on PostgreSQL and SQL
Server.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, backfill_ddl

revision = "20261225_0100_access_starter"
down_revision = "20261224_0300_eval_runs_delete"
branch_labels = None
depends_on = None

CHAIN = "agents"
RUNS = """
UPDATE engine_runs SET created_by = started_via, started_via = NULL
WHERE started_via = 'event:tools/tool_access.requested'
AND (status NOT IN ('succeeded', 'failed', 'cancelled') OR (status = 'failed' AND outcome = 'not_applied'))
"""


def _runs() -> sa.Table:
    """engine_runs as far as its policy needs, as of this revision."""
    return sa.Table(
        "engine_runs",
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team_id", sa.String(64)),
        info={**TENANT_SCOPED, **TEAM_OWNED},
    )


def upgrade() -> None:
    before, after = backfill_ddl([_runs()], op.get_context().dialect.name, chain=CHAIN)
    for statement in (*before, RUNS, *after):
        op.execute(statement)


def downgrade() -> None:
    # Data only: the code before this revision reads a run started by its event as it reads any event's run, and giving
    # the asker back would lose the decision again. Rendered as SQL it writes nothing.
    if not op.get_context().as_sql:
        print("20261225_0100_access_starter: access runs keep their event as starter")
