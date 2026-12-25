"""A tool access request that already waits no longer runs as its asker

Revision ID: 20261225_0100_access_starter
Revises: 20261224_0300_eval_runs_delete

tools-service no longer names the asker as the actor of tool_access.requested: the run lives in the deciding team, where
the asker may be no member, and its apply step was refused a token for them there. A run that started before still
carries them, so an unfinished one takes the event as its starter, as a new one does. The stored event drops the actor
too, because a later attempt of it takes its starter from there. The payload still says who asked. A finished run keeps
what it recorded. Runs on PostgreSQL and SQL Server.
"""

from __future__ import annotations

from alembic import op

revision = "20261225_0100_access_starter"
down_revision = "20261224_0300_eval_runs_delete"
branch_labels = None
depends_on = None

VIA = "event:tools/tool_access.requested"
RUNS = f"""
UPDATE engine_runs SET created_by = started_via, started_via = NULL
WHERE started_via = '{VIA}' AND status NOT IN ('succeeded', 'failed', 'cancelled')
"""
EVENTS = "UPDATE service_events SET actor = NULL WHERE source = 'tools' AND name = 'tool_access.requested'"
POLICIES = ("ops_security.engine_runs_isolation", "ops_security.service_events_tenant")


def upgrade() -> None:
    dialect = op.get_context().dialect.name
    if dialect == "postgresql":
        # The migrating role may own the tables; FORCE row-level security would otherwise hide every row from it.
        op.execute("SET LOCAL row_security = off")
    # SQL Server applies a policy to every user, the owner too, so both are off inside this transaction only.
    _policies(dialect, "OFF")
    op.execute(RUNS)
    op.execute(EVENTS)
    _policies(dialect, "ON")


def _policies(dialect: str, state: str) -> None:
    if dialect != "mssql":
        return
    for name in POLICIES:
        # In EXEC: SQL Server resolves the name when it compiles the batch, and an absent policy would fail it.
        alter = f"EXEC (N'ALTER SECURITY POLICY {name} WITH (STATE = {state})')"
        op.execute(f"IF OBJECT_ID(N'{name}', N'SP') IS NOT NULL {alter}")


def downgrade() -> None:
    """Nothing to undo: which person a changed run was started for is in its input, and no reader needs it back."""
