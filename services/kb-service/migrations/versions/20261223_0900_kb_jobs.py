"""Syncs and rebuilds become jobs, and the job worker beats to the database

kb_jobs holds one row per sync or rebuild (ops_store.jobs): claimed by one worker at a time under a lease, so a queued
run survives a restart and runs once across servers. It is a team table with the same policy as the others; the tenant
role writes it in the transaction that writes the run, and the system role claims and renews every tenant's rows.
kb_heartbeats holds one row per process instance (no tenant data, the system role alone). kb_runs gains the columns of
a queued run, and one queued run of each kind per source. Nothing is backfilled: a run left running before this is
still ended by its source's lapsed lease. Runs on PostgreSQL and SQL Server.

Revision ID: 20261223_0900_kb_jobs
Revises: 20261222_0900_source_access
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_store.schema import TENANT_SCOPED, isolation_ddl, isolation_drop_ddl, mssql_predicates_ddl, team_owned

revision = "20261223_0900_kb_jobs"
down_revision = "20261222_0900_source_access"
branch_labels = None
depends_on = None

CHAIN = "kb"
ROLE = "ops_kb_tenant"
SYSTEM_ROLE = "ops_kb_system"
JOBS = "kb_jobs"
HEARTBEATS = "kb_heartbeats"
QUEUED_RUN = "uq_kb_runs_queued"
WAITING = "status = 'queued' AND attempt IS NULL"
# SQL Server counts two empty kinds as equal, so a new install leaves them out of the index, and so does this.
WAITING_MSSQL = f"{WAITING} AND job_kind IS NOT NULL"


def _marked(name: str = JOBS) -> sa.Table:
    return sa.Table(
        name,
        sa.MetaData(),
        sa.Column("tenant_id", sa.String(64)),
        sa.Column("team", sa.String(64)),
        info={**TENANT_SCOPED, **team_owned("team")},
    )


def _column_type(column: sa.Column[Any]) -> str:
    return column.type.compile(dialect=mssql.dialect())


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    for name, kind in (
        ("job_kind", sa.String(16)),
        ("queued_at", sa.DateTime(timezone=True)),
        ("job_options", sa.JSON()),
        ("attempt", sa.Integer()),
        ("next_try_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("kb_runs", sa.Column(name, kind))
    op.create_index(
        QUEUED_RUN,
        "kb_runs",
        ["tenant_id", "source_id", "job_kind"],
        unique=True,
        postgresql_where=sa.text(WAITING),
        mssql_where=sa.text(WAITING_MSSQL),
    )
    epoch = sa.Float(asdecimal=False)
    op.create_table(
        JOBS,
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("claimed_by", sa.String(200)),
        sa.Column("lease_expires_at", epoch),
        sa.Column("available_at", epoch, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("lapses", sa.Integer, nullable=False),
        sa.Column("generation", sa.Integer, nullable=False),
        sa.Column("error", sa.String(2000)),
        sa.Column("created_at", epoch, nullable=False),
        sa.Column("finished_at", epoch),
        sa.UniqueConstraint("tenant_id", "kind", "key", name=f"uq_{JOBS}_key"),
    )
    op.create_index(f"ix_{JOBS}_due", JOBS, ["status", "available_at"])
    op.create_table(
        HEARTBEATS,
        sa.Column("process", sa.String(64), primary_key=True),
        sa.Column("instance", sa.String(200), primary_key=True),
        sa.Column("started_at", epoch, nullable=False),
        sa.Column("last_run_at", epoch),
        sa.Column("last_ok_at", epoch),
        sa.Column("next_run_at", epoch),
        sa.Column("done_hour", sa.Integer, nullable=False, server_default="0"),
        sa.Column("waiting", sa.Integer),
        sa.Column("last_error", sa.String(2000)),
        sa.Column("last_error_at", epoch),
    )
    if dialect == "mssql":
        for statement in mssql_predicates_ddl(CHAIN, [_marked()], column_type=_column_type, system_user=SYSTEM_ROLE):
            op.execute(statement)
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {JOBS} TO {ROLE}")
        op.execute(f"GRANT USAGE ON SEQUENCE {JOBS}_id_seq TO {ROLE}")
        # A worker claims, renews and gives back every tenant's jobs; heartbeats are the system role's alone.
        op.execute(f"GRANT SELECT, UPDATE ON {JOBS} TO {SYSTEM_ROLE}")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {HEARTBEATS} TO {SYSTEM_ROLE}")
    if dialect in ("postgresql", "mssql"):
        for statement in isolation_ddl(_marked(), dialect, kind="team", chain=CHAIN):
            op.execute(statement)


def downgrade() -> None:
    # SQL Server refuses to drop a table its security policy still names.
    if op.get_bind().dialect.name in ("postgresql", "mssql"):
        for statement in isolation_drop_ddl(_marked(), op.get_bind().dialect.name):
            op.execute(statement)
    op.drop_table(HEARTBEATS)
    op.drop_index(f"ix_{JOBS}_due", table_name=JOBS)
    op.drop_table(JOBS)
    op.drop_index(QUEUED_RUN, table_name="kb_runs")
    # SQL Server has no default on these columns, so each drops as it is.
    with op.batch_alter_table("kb_runs") as b:
        for name in ("next_try_at", "attempt", "job_options", "queued_at", "job_kind"):
            b.drop_column(name)
