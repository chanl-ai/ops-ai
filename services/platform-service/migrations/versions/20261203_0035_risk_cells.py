"""built-in grid: the risk area

The access catalogue gains the area `risk` (the AI Risk area's routes, platform-service /v1/risk): `view` reads,
`run` asks the risk knowledge, `edit` rewrites or regenerates a drafted risk, `decide` accepts one. A role's stored rows
decide over its seed (`effective_grids`), so each built-in role a workspace already stores gets the rows its seed now
holds: Admin and Builder every action, Reviewer view, run and decide, Viewer view. Chat user, Security admin, Owner and
every team's own role get none. A built-in role with no stored rows is left alone: its seed already holds the cells,
and stored rows would replace that whole seed. Every table it reads or writes has its isolation policy set aside
(`backfill_ddl`) so it sees every tenant's rows, and each tenant's permission version rises so the next request reads
the new cells. Running it again adds nothing. The downgrade removes the area's rows: the code before this revision
refuses a cell outside its catalogue.

Revision ID: 20261203_0035_risk_cells
Revises: 20261130_1200_chat_own_cells
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261203_0035_risk_cells"
down_revision = "20261130_1200_chat_own_cells"
branch_labels = None
depends_on = None

CHAIN = "platform"
# The catalogue's actions and the seed's risk cells per built-in role, frozen at this revision.
EVERY = ("view", "create", "edit", "publish", "delete", "run", "decide", "manage")
CELLS = {
    "admin": EVERY,
    "builder": EVERY,
    "reviewer": ("view", "run", "decide"),
    "viewer": ("view",),
}


def _add(role: str, action: str) -> str:
    # Only a built-in role that already stores rows: the EXISTS keeps a role whose seed decides out.
    return (
        "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
        f"SELECT r.tenant_id, r.id, 'risk', '{action}', 'all' FROM roles r WHERE r.id = '{role}' AND r.builtin "
        "AND EXISTS (SELECT 1 FROM role_permissions s WHERE s.tenant_id = r.tenant_id AND s.role_id = r.id) "
        "AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = r.tenant_id "
        f"AND p.role_id = r.id AND p.area = 'risk' AND p.action = '{action}')"
    )


REMOVE = "DELETE FROM role_permissions WHERE area = 'risk'"
BUMP = "UPDATE tenants SET permission_version = permission_version + 1"


def _key(name: str) -> sa.Column[str]:
    # `tenants` is isolated by its own key (ops_store.schema.tenant_column), every other table by tenant_id.
    return (
        sa.Column("id", sa.String(64), primary_key=True) if name == "tenants" else sa.Column("tenant_id", sa.String(64))
    )


def _policed() -> list[sa.Table]:
    return [
        sa.Table(name, sa.MetaData(), _key(name), info=TENANT_SCOPED)
        for name in ("roles", "role_permissions", "tenants")
    ]


def _run(*statements: str) -> None:
    before, after = backfill_ddl(_policed(), op.get_bind().dialect.name, chain=CHAIN, kind="tenant")
    for statement in (*before, *statements, *after):
        op.execute(statement)


def upgrade() -> None:
    _run(*(_add(role, action) for role, actions in CELLS.items() for action in actions), BUMP)


def downgrade() -> None:
    _run(REMOVE, BUMP)
