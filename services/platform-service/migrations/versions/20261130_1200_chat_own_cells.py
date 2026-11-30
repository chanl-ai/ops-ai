"""`chat.edit` and `chat.delete`, own scope, on every workspace's Reviewer, Viewer and Chat user roles

The public thread routes let a person rename, pin, rate, set and hide their own conversations; the catalogue gives
those changes their own cells, so a team can untick hiding for a role. Admin and Builder hold both cells at `all`
already. The other roles a person chats in get them at `own` here (a role's stored rows decide over its seed,
`effective_grids`); a workspace made later is seeded from the catalogue. Every table it reads or writes has its
isolation policy set aside (`backfill_ddl`) so it sees every tenant's rows, and each tenant's permission version rises
so the next request reads the new cells. Running it again adds nothing. The downgrade removes the own-scope rows.

Revision ID: 20261130_1200_chat_own_cells
Revises: 20261128_1500_team_settings_cell
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261130_1200_chat_own_cells"
down_revision = "20261128_1500_team_settings_cell"
branch_labels = None
depends_on = None

CHAIN = "platform"
ROLES = ("reviewer", "viewer", "chat_user")
ACTIONS = ("edit", "delete")
IDS = ", ".join(f"'{r}'" for r in ROLES)


def _add(action: str) -> str:
    return (
        "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
        f"SELECT r.tenant_id, r.id, 'chat', '{action}', 'own' FROM roles r WHERE r.id IN ({IDS}) "
        "AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = r.tenant_id "
        f"AND p.role_id = r.id AND p.area = 'chat' AND p.action = '{action}')"
    )


REMOVE = (
    f"DELETE FROM role_permissions WHERE role_id IN ({IDS}) AND area = 'chat' AND action IN ('edit', 'delete') "
    "AND scope = 'own'"
)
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
    _run(*(_add(action) for action in ACTIONS), BUMP)


def downgrade() -> None:
    _run(REMOVE, BUMP)
