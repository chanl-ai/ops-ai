"""`team` cells on every workspace's Admin role: the team's default agent is changed with `team.manage`

The access catalogue gains the area `team`, the team's own choices on Settings, General. Its `manage` sets the
default agent every member's new chat starts on, which `chat.manage` decided before; Builder holds `chat.manage`
since D59 (to raise a spent chat's budget), so a builder could change the default though D59 keeps the team's settings
with its admins. Admin holds every cell, so each existing Admin role gets the eight `team` rows here (a role's stored
rows decide over its seed, `effective_grids`); a workspace made later is seeded from the catalogue. No other role gets
them: a builder, or a custom role that held `chat.manage`, no longer changes the default until an admin ticks
`team.manage` on its role. Every table it reads or writes has its isolation policy set aside (`backfill_ddl`) so it sees
every tenant's rows, and each tenant's permission version rises so the next request reads the new cells. Running it
again adds nothing. The downgrade removes the rows: the code before this revision refuses a cell outside its catalogue.

Revision ID: 20261128_1500_team_settings_cell
Revises: 20261125_1300_install_owner
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261128_1500_team_settings_cell"
down_revision = "20261125_1300_install_owner"
branch_labels = None
depends_on = None

CHAIN = "platform"
# The actions of the catalogue, frozen at this revision.
EVERY = ("view", "create", "edit", "publish", "delete", "run", "decide", "manage")


def _add(action: str) -> str:
    return (
        "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
        f"SELECT r.tenant_id, r.id, 'team', '{action}', 'all' FROM roles r WHERE r.id = 'admin' "
        "AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = r.tenant_id "
        f"AND p.role_id = r.id AND p.area = 'team' AND p.action = '{action}')"
    )


REMOVE = "DELETE FROM role_permissions WHERE area = 'team'"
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
    _run(*(_add(action) for action in EVERY), BUMP)


def downgrade() -> None:
    _run(REMOVE, BUMP)
