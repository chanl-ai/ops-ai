"""`knowledge_flags.create` on every built-in team role: a member says a document is wrong

The access catalogue gains the area `knowledge_flags`, whose one action `create` raises a flag on a knowledge document.
Admin, Builder, Reviewer and Viewer get the row (a role's stored rows decide over its seed, `effective_grids`); Chat
user and custom roles do not. The roles' isolation policies are set aside (`backfill_ddl`) so every tenant's rows are
seen, and each tenant's permission version rises. Running it again adds nothing. The downgrade removes the rows.

Revision ID: 20261224_0900_flags_cell
Revises: 20261222_0200_risk_handover
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261224_0900_flags_cell"
down_revision = "20261222_0200_risk_handover"
branch_labels = None
depends_on = None

CHAIN = "platform"
ADD = (
    "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
    "SELECT r.tenant_id, r.id, 'knowledge_flags', 'create', 'all' FROM roles r "
    "WHERE r.id IN ('admin', 'builder', 'reviewer', 'viewer') "
    "AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = r.tenant_id "
    "AND p.role_id = r.id AND p.area = 'knowledge_flags' AND p.action = 'create')"
)
REMOVE = "DELETE FROM role_permissions WHERE area = 'knowledge_flags'"
BUMP = "UPDATE tenants SET permission_version = permission_version + 1"


def _key(name: str) -> sa.Column[str]:
    # `tenants` is isolated by its own key (ops_store.schema.tenant_column), every other table by tenant_id.
    return (
        sa.Column("id", sa.String(64), primary_key=True) if name == "tenants" else sa.Column("tenant_id", sa.String(64))
    )


def _run(*statements: str) -> None:
    policed = [
        sa.Table(name, sa.MetaData(), _key(name), info=TENANT_SCOPED)
        for name in ("roles", "role_permissions", "tenants")
    ]
    before, after = backfill_ddl(policed, op.get_bind().dialect.name, chain=CHAIN, kind="tenant")
    for statement in (*before, *statements, *after):
        op.execute(statement)


def upgrade() -> None:
    _run(ADD, BUMP)


def downgrade() -> None:
    _run(REMOVE, BUMP)
