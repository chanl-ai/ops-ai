"""The install's shared default model: a call-log flag, start-up's settings digest, an audit outbox, alias delete

model_call_log gains served_by_shared, set when the install's shared scope (ops_service_kit.tenancy.SHARED_SCOPE)
served the call, so the shared key's bill can be matched to accounts without writing the install's endpoint, key name
or region on an account's row. provider_connections gains written_from, the digest of the settings start-up last wrote
the shared connection from. models_outbox holds the audit entries of changes in the shared scope until the relay
delivers them to platform-service. ops_models_tenant may now delete an account's own alias. PostgreSQL and SQL Server.

Revision ID: 20261128_1600_shared_default
Revises: 20261128_0015_conn_per_account
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import mssql_drop_default_ddl

revision = "20261128_1600_shared_default"
down_revision = "20261128_0015_conn_per_account"
branch_labels = None
depends_on = None

ROLE = "ops_models_tenant"
OUTBOX = "models_outbox"


def upgrade() -> None:
    dialect = op.get_context().dialect.name
    op.add_column(
        "model_call_log", sa.Column("served_by_shared", sa.Boolean, nullable=False, server_default=sa.false())
    )
    op.add_column("provider_connections", sa.Column("written_from", sa.String(64)))
    op.create_table(
        OUTBOX,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("event_key", sa.String(200), nullable=False),
        sa.Column("actor", sa.String(320)),
        sa.Column("payload", sa.JSON, nullable=False),
        sa.Column("created_at", sa.Float(asdecimal=False), nullable=False),
        sa.Column("next_at", sa.Float(asdecimal=False)),
        sa.Column("sent_at", sa.Float(asdecimal=False)),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text),
    )
    op.create_index(f"ix_{OUTBOX}_due", OUTBOX, ["sent_at", "next_at"])
    if dialect == "postgresql":
        # The entry commits with the shared-scope change it records, in that change's transaction as ROLE.
        op.execute(f"GRANT INSERT ON {OUTBOX} TO {ROLE}")
        # An account deletes its own alias (DELETE /v1/models/aliases/{name}); the row policy holds it to its rows.
        op.execute(f"GRANT DELETE ON model_aliases TO {ROLE}")


def downgrade() -> None:
    dialect = op.get_context().dialect.name
    if dialect == "postgresql":
        op.execute(f"REVOKE DELETE ON model_aliases FROM {ROLE}")
        op.execute(f"REVOKE ALL ON {OUTBOX} FROM {ROLE}")
    op.drop_index(f"ix_{OUTBOX}_due", table_name=OUTBOX)
    op.drop_table(OUTBOX)
    op.drop_column("provider_connections", "written_from")
    if dialect == "mssql":
        op.execute(mssql_drop_default_ddl("model_call_log", "served_by_shared"))
    op.drop_column("model_call_log", "served_by_shared")
