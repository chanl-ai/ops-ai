"""cached_tokens: both call tables gain the cached and cache-write token counts, aliases their two prices

model_call_log and model_calls_untenanted gain cached_input_tokens and cache_write_tokens: the part of a call's
input_tokens the provider read from its prompt cache, and the part it wrote to it. Both are numbers, 0 for a call with
neither, so sums need no null handling. model_aliases gains cached_input_per_million and cache_write_per_million, the
prices of those two parts; null prices the part as input. A not-null column with a constant default and a nullable
column are both added without rewriting the table on either database. Adding a column still takes the table's
exclusive lock, which waits behind an open call and holds every later call behind it, so each step gives up after
LOCK_TIMEOUT and is run again.

Revision ID: 20261228_1000_cached_tokens
Revises: 20261223_1500_connection_delete
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import mssql_drop_default_ddl

revision = "20261228_1000_cached_tokens"
down_revision = "20261223_1500_connection_delete"
branch_labels = None
depends_on = None

LOCK_TIMEOUT_MS = 3000
CALL_TABLES = ("model_call_log", "model_calls_untenanted")
COUNTS = ("cached_input_tokens", "cache_write_tokens")
PRICES = ("cached_input_per_million", "cache_write_per_million")


def _bounded_wait() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"SET LOCAL lock_timeout = {LOCK_TIMEOUT_MS}")
    elif op.get_bind().dialect.name == "mssql":
        op.execute(f"SET LOCK_TIMEOUT {LOCK_TIMEOUT_MS}")


def upgrade() -> None:
    _bounded_wait()
    for table in CALL_TABLES:
        for count in COUNTS:
            op.add_column(table, sa.Column(count, sa.Integer(), nullable=False, server_default="0"))
    for price in PRICES:
        op.add_column("model_aliases", sa.Column(price, sa.Numeric(18, 6), nullable=True))


def downgrade() -> None:
    _bounded_wait()
    for price in PRICES:
        op.drop_column("model_aliases", price)
    for table in CALL_TABLES:
        for count in COUNTS:
            if op.get_bind().dialect.name == "mssql":
                # SQL Server names a default as a constraint, which holds the column until it is dropped.
                op.execute(mssql_drop_default_ddl(table, count))
            op.drop_column(table, count)
