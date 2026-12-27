"""the AI Risk review hand-over: each assessment's hand-over mark and the lookup that finds unmarked ones

Reviews saved before they had ids reached no queue. At start, platform-service finds the teams holding an intake no
start has handed over (`handed_over_at` empty) and, in each team's own transaction, gives each waiting review of a
project's latest intake an id and one request event, ends those still waiting on earlier intakes, and marks every
intake it saw. The search runs before any tenant is chosen, so it is a lookup like migration 0026's, returning tenant
and team ids only, for workspaces neither closed nor being purged; on PostgreSQL its owner may read three columns
of the table and nothing else (on a superuser install; elsewhere the migrator owns it, as the DBA bundle does).
No row is marked here: an intake saved before this revision is handed over at the next
start, and one saved after it is marked as it is saved.

SQL Server's function is made here, from its own body, since migration 0042 made only the lookups that existed then.
Downgrade drops the function and the column.

Revision ID: 20261222_0200_risk_handover
Revises: 20261222_0100_risk_register
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261222_0200_risk_handover"
down_revision = "20261222_0100_risk_register"
branch_labels = None
depends_on = None

TENANT = "ops_platform_tenant"
LOOKUP = "ops_platform_lookup"
RUNTIME = "ops_platform_runtime"
SYSTEM_USER = "ops_platform_system"
NAME = "platform_risk_handover"
PG = f"{NAME}()"
# The body as made today; a later change to it is a new migration.
MSSQL = (
    f"CREATE FUNCTION dbo.{NAME} ()\nRETURNS @found TABLE (tenant_id VARCHAR(400), team_id VARCHAR(400))\n"
    f"WITH EXECUTE AS '{SYSTEM_USER}'\nAS BEGIN\n    INSERT INTO @found SELECT DISTINCT a.tenant_id, a.team_id "
    "FROM dbo.risk_assessments a JOIN dbo.tenants t ON t.id = a.tenant_id WHERE a.handed_over_at IS NULL "
    "AND t.status NOT IN ('closed', 'purging');\n    RETURN;\nEND"
)


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.add_column("risk_assessments", sa.Column("handed_over_at", sa.String(40)))
    if dialect == "postgresql":
        op.execute(f"GRANT SELECT (tenant_id, team_id, handed_over_at) ON risk_assessments TO {LOOKUP}")
        op.execute(f"CREATE POLICY risk_assessments_lookup ON risk_assessments FOR SELECT TO {LOOKUP} USING (true)")
        op.execute(
            f"CREATE FUNCTION {PG} RETURNS TABLE (tenant_id varchar, team_id varchar) "
            "AS $$ SELECT DISTINCT a.tenant_id, a.team_id FROM public.risk_assessments a "
            "JOIN public.tenants t ON t.id = a.tenant_id "
            "WHERE a.handed_over_at IS NULL AND t.status NOT IN ('closed', 'purging') $$ "
            "LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp"
        )
        # A new owner needs CREATE on the schema, which the lookup role does not hold, so only a superuser can hand
        # the function over. Elsewhere it stays the migrator's, as the DBA bundle (dumped without owners) leaves it.
        # The check runs in the database, so the revision renders as SQL for that bundle.
        op.execute(
            "DO $$ BEGIN IF (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN "
            f"ALTER FUNCTION {PG} OWNER TO {LOOKUP}; END IF; END $$"
        )
        op.execute(f"REVOKE ALL ON FUNCTION {PG} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {PG} TO {TENANT}")
    if dialect == "mssql":
        op.execute(f"EXEC (N'{MSSQL.replace(chr(39), chr(39) * 2)}')")
        op.execute(f"IF USER_ID(N'{RUNTIME}') IS NOT NULL EXEC (N'GRANT SELECT ON dbo.{NAME} TO {RUNTIME}')")


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute(f"DROP FUNCTION {PG}")
        op.execute("DROP POLICY risk_assessments_lookup ON risk_assessments")
        op.execute(f"REVOKE SELECT (tenant_id, team_id, handed_over_at) ON risk_assessments FROM {LOOKUP}")
    if dialect == "mssql":
        op.execute(f"IF OBJECT_ID(N'dbo.{NAME}', N'TF') IS NOT NULL DROP FUNCTION dbo.{NAME}")
    op.drop_column("risk_assessments", "handed_over_at")
