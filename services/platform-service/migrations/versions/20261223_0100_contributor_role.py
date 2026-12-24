"""roles: the built-in role Project contributor in every workspace

AI Risk's first role from its manifest. It holds knowledge and files at scope `shared` (only the items that name the
person), its own chats and memory, and running a chat. Each tenant without the role gets it and its grid, and its
permission version rises once so every service reads the new grid on the next request. A second run adds nothing.
The cells are written out here as the manifest held them at this revision; a later change to the manifest is a new
migration. Both ways are set-based SQL, so they render as offline SQL for a DBA.

Revision ID: 20261223_0100_contributor_role
Revises: 20261222_0200_risk_handover
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261223_0100_contributor_role"
down_revision = "20261222_0200_risk_handover"
branch_labels = None
depends_on = None

ROLE = "project_contributor"
NAME = "Project contributor"
DESCRIPTION = (
    "Works on the knowledge and files of the risk projects they are named on, and chats with the team's agents in "
    "their own threads. Opens nothing else in AI Risk."
)
CELLS = (
    ("knowledge", "view", "shared"),
    ("knowledge", "create", "shared"),
    ("knowledge", "edit", "shared"),
    ("files", "view", "shared"),
    ("files", "create", "shared"),
    ("files", "edit", "shared"),
    ("chat", "view", "own"),
    ("chat", "edit", "own"),
    ("chat", "delete", "own"),
    ("chat", "run", "all"),
    ("memory", "edit", "own"),
)
POLICED = ("tenants", "roles", "role_permissions")
MISSING = f"NOT EXISTS (SELECT 1 FROM roles r WHERE r.tenant_id = t.id AND r.id = '{ROLE}')"


def _policed(names: tuple[str, ...]) -> list[sa.Table]:
    md = sa.MetaData()
    key = {"tenants": sa.Column("id", sa.String(64), primary_key=True)}
    return [sa.Table(n, md, key.get(n, sa.Column("tenant_id", sa.String(64))), info=TENANT_SCOPED) for n in names]


def _over_every_tenant(dialect: str, statements: list[str]) -> list[str]:
    """`statements` with each policed table's isolation set aside (`backfill_ddl`), since a deploy migrates with no
    tenant context and SQL Server's security policies would show it no row."""
    before, after = backfill_ddl(_policed(POLICED), dialect, chain="platform", kind="tenant")
    return [*before, *statements, *after]


def writes(dialect: str) -> list[str]:
    """The version first, while the tenants still lack the role; then the role, then its cells."""
    true = "1" if dialect == "mssql" else "true"
    description = DESCRIPTION.replace("'", "''")
    cells = " UNION ALL ".join(f"SELECT '{a}' AS area, '{x}' AS action, '{s}' AS scope" for a, x, s in CELLS)
    return [
        "UPDATE tenants SET permission_version = permission_version + 1 "
        f"WHERE id IN (SELECT t.id FROM tenants t WHERE {MISSING})",
        "INSERT INTO roles (tenant_id, id, name, builtin, description, created_at) "
        f"SELECT t.id, '{ROLE}', '{NAME}', {true}, '{description}', t.created_at FROM tenants t WHERE {MISSING}",
        "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
        f"SELECT r.tenant_id, r.id, c.area, c.action, c.scope FROM roles r CROSS JOIN ({cells}) c "
        f"WHERE r.id = '{ROLE}' AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = r.tenant_id "
        "AND p.role_id = r.id AND p.area = c.area AND p.action = c.action)",
    ]


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    for statement in _over_every_tenant(dialect, writes(dialect)):
        op.execute(statement)


def downgrade() -> None:
    """Holders lose the role with it; their other roles stay."""
    dialect = op.get_bind().dialect.name
    drops = [
        "UPDATE tenants SET permission_version = permission_version + 1 "
        f"WHERE id IN (SELECT tenant_id FROM roles WHERE id = '{ROLE}')",
        f"DELETE FROM role_assignments WHERE role_id = '{ROLE}'",
        f"DELETE FROM role_permissions WHERE role_id = '{ROLE}'",
        f"DELETE FROM roles WHERE id = '{ROLE}'",
    ]
    for statement in _over_every_tenant(dialect, drops):
        op.execute(statement)
