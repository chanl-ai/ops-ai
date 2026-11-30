"""`chat.edit` and `chat.delete`, own scope, on every workspace role a person chats in

The public thread routes let a person rename, pin, rate, set and hide their own conversations, and every one of those
changes now asks for its own cell (`changeable_thread`). Admin and Builder hold both cells at `all` already. Every
other role whose stored rows let it chat (`chat.view` or `chat.run`), built in or a team's own, gains both at `own`.
A role with no stored rows is left alone: it answers its catalogue seed, which already holds the cells, and two
stored rows would replace that whole seed (`effective_grids`). A role that already holds the cell at any scope keeps
its row. Every table it reads or writes has its isolation policy set aside
(`backfill_ddl`) so it sees every tenant's rows, and each tenant's permission version rises so the next request reads
the new cells. Running it again adds nothing. The downgrade removes the own-scope rows of those two cells.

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
ACTIONS = ("edit", "delete")


def _add(action: str) -> str:
    # Only roles that already chat through stored rows; the EXISTS on chat.view/run also keeps a role with no stored
    # rows (its seed decides) out.
    return (
        "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
        f"SELECT r.tenant_id, r.id, 'chat', '{action}', 'own' FROM roles r "
        "WHERE EXISTS (SELECT 1 FROM role_permissions c WHERE c.tenant_id = r.tenant_id AND c.role_id = r.id "
        "AND c.area = 'chat' AND c.action IN ('view', 'run')) "
        "AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = r.tenant_id "
        f"AND p.role_id = r.id AND p.area = 'chat' AND p.action = '{action}')"
    )


REMOVE = "DELETE FROM role_permissions WHERE area = 'chat' AND action IN ('edit', 'delete') AND scope = 'own'"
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
