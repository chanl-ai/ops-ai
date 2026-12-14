"""Readings and extractions become jobs, and documents' background processes beat to the database

documents_jobs holds one row per reading or extraction for its whole life (ops_store.jobs): claimed by one worker at a
time under a lease, so a queued reading survives a restart and runs once across servers. It is a team table like
documents_readings, with the same policy; the tenant role writes it in the transaction of the change that asks for
the work, and the system role claims and renews every tenant's rows. documents_heartbeats holds one row per process
instance (no tenant data, the system role alone), so /health/background on one server sees the readers of the others.

Every reading still queued or being read gets one queued job, its tries copied, so the next worker resumes it at its
last page. Runs on PostgreSQL and SQL Server.

Revision ID: documents_0026
Revises: documents_0025
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_store.schema import (
    TENANT_SCOPED,
    backfill_ddl,
    isolation_ddl,
    isolation_drop_ddl,
    mssql_predicates_ddl,
    team_owned,
)

revision = "documents_0026"
down_revision = "documents_0025"
branch_labels = None
depends_on = None

CHAIN = "documents"
ROLE = "ops_documents_tenant"
SYSTEM_ROLE = "ops_documents_system"
JOBS = "documents_jobs"
HEARTBEATS = "documents_heartbeats"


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


def _now(dialect: str) -> str:
    """Unix seconds on the database's clock, as ops_store.dialect.db_epoch reads them."""
    if dialect == "mssql":
        return "CAST(DATEDIFF_BIG(MILLISECOND, '1970-01-01', SYSUTCDATETIME()) AS FLOAT) / 1000.0"
    return "EXTRACT(EPOCH FROM now())"


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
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
    if dialect not in ("postgresql", "mssql"):
        return
    # The job key is the reading's (ops_documents.store.readings.job_key): team, digest, reader version, settings key.
    # Every tenant's readings are read as the owner, their policy set aside for the backfill alone (backfill_ddl);
    # the jobs table has no policy yet.
    now = _now(dialect)
    backfill = (
        f"INSERT INTO {JOBS} (tenant_id, team, kind, {'[key]' if dialect == 'mssql' else 'key'}, status, "
        "available_at, attempts, lapses, generation, created_at) "
        "SELECT tenant_id, team, 'reading', CONCAT(team, ':', file_digest, ':', reader_version, ':', settings_key), "
        f"'queued', {now}, attempts, 0, 0, {now} FROM documents_readings WHERE status IN ('queued', 'reading')"
    )
    before, after = backfill_ddl([_marked("documents_readings")], dialect, chain=CHAIN)
    for statement in [*before, backfill, *after]:
        op.execute(statement)
    if dialect == "mssql":
        for statement in mssql_predicates_ddl(CHAIN, [_marked()], column_type=_column_type, system_user=SYSTEM_ROLE):
            op.execute(statement)
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {JOBS} TO {ROLE}")
        op.execute(f"GRANT USAGE ON SEQUENCE {JOBS}_id_seq TO {ROLE}")
        # A worker claims, renews and gives back every tenant's jobs; heartbeats are the system role's alone.
        op.execute(f"GRANT SELECT, UPDATE ON {JOBS} TO {SYSTEM_ROLE}")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {HEARTBEATS} TO {SYSTEM_ROLE}")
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
