"""models_system: a system role for models_outbox's relay

The relay reads, marks and prunes every entry of models_outbox, across tenants. It ran as the service's login, whose
table grants (roles.sql, GRANT ... ON ALL TABLES) cover only the tables that existed when the login was made, so on an
install made before 20261128_1600 the login held only the INSERT its tenant role grants and the relay was refused.
ops_models_system (BYPASSRLS), granted that outbox alone, is the role the relay now switches to, as kb's and files'
relays do; the runtime login becomes a member.

On SQL Server the same principal is a user without a login that ops_models_runtime alone may impersonate, made and
granted by deploy/database/golden/mssql/grants.sql (deploy/database/mssql.py SYSTEM_USERS). As kb_0026 did for kb, the
models predicate functions are made again passing that user, so every chain's system user is admitted the same way;
its grants still limit it to models_outbox. The functions are schema-bound to every policy that uses them, so each
policed models table loses its policy, the two functions are made again, and each policy comes back. Downgrade makes
them again without it.

Revision ID: 20261129_0900_models_system
Revises: 20261128_1600_shared_default
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_store.schema import (
    MSSQL_SECURITY,
    TENANT_SCOPED,
    isolation_ddl,
    isolation_drop_ddl,
    member_ddl,
    mssql_predicates_ddl,
    role_ddl,
)

revision = "20261129_0900_models_system"
down_revision = "20261128_1600_shared_default"
branch_labels = None
depends_on = None

CHAIN = "models"
SYSTEM_ROLE = "ops_models_system"
LOGIN = "ops_models_runtime"
OUTBOX = "models_outbox"
# Every models table a SQL Server security policy binds to the predicate functions at this revision (models_0009,
# models_0010, models_0012, 20261128_0015).
POLICED = ("provider_connections", "provider_keys", "model_key_tenants", "model_call_log", "model_aliases")


def _marked(name: str) -> sa.Table:
    return sa.Table(name, sa.MetaData(), sa.Column("tenant_id", sa.String(64)), info=TENANT_SCOPED)


def _column_type(column: sa.Column[Any]) -> str:
    return column.type.compile(dialect=mssql.dialect())


def _reissue_predicates(system_user: str | None) -> None:
    tables = [_marked(n) for n in POLICED]
    for table in tables:
        for statement in isolation_drop_ddl(table, "mssql"):
            op.execute(statement)
    for part in ("read", "write"):
        fn = f"{MSSQL_SECURITY}.{CHAIN}_tenant_{part}"
        op.execute(f"IF OBJECT_ID(N'{fn}', N'IF') IS NOT NULL DROP FUNCTION {fn}")
    for statement in mssql_predicates_ddl(CHAIN, tables, column_type=_column_type, system_user=system_user):
        op.execute(statement)
    for table in tables:
        for statement in isolation_ddl(table, "mssql", chain=CHAIN):
            op.execute(statement)


def upgrade() -> None:
    dialect = op.get_context().dialect.name
    if dialect == "postgresql":
        op.execute(role_ddl(SYSTEM_ROLE, bypass=True))
        op.execute(f"GRANT SELECT, UPDATE, DELETE ON {OUTBOX} TO {SYSTEM_ROLE}")
        op.execute(member_ddl(SYSTEM_ROLE, LOGIN))
    elif dialect == "mssql":
        _reissue_predicates(SYSTEM_ROLE)


def downgrade() -> None:
    dialect = op.get_context().dialect.name
    # Roles are cluster-wide and another database's chain may hold this one, so only this database's grant goes.
    if dialect == "postgresql":
        op.execute(f"REVOKE ALL ON {OUTBOX} FROM {SYSTEM_ROLE}")
    elif dialect == "mssql":
        _reissue_predicates(None)
