"""Builder's secrets cells on every workspace: a team's builders add, change and remove that team's own secrets

The built-in Builder role holds `secrets_egress` create, edit and delete (the access catalogue's `_TEAM_SECRETS`),
checked in the team that owns the secret. The Security team keeps the egress list and workspace-wide secrets
(`manage`), and a workspace that wants only Security to add secrets turns on `securityTeamAddsSecrets`.

A workspace's stored rows decide over the seed (`effective_grids`), so each existing Builder role gets the three rows
here; a workspace made later is seeded from the catalogue. Every table it reads or writes has its isolation policy set
aside (`backfill_ddl`) so it sees every tenant's rows, and each tenant's permission version rises so the next request
reads the new cells. Running it again adds nothing. The downgrade removes the rows.

Revision ID: 20261129_0100_builder_secrets
Revises: 20261128_1500_team_settings_cell
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261129_0100_builder_secrets"
down_revision = "20261128_1500_team_settings_cell"
branch_labels = None
depends_on = None

CHAIN = "platform"
ACTIONS = ("create", "edit", "delete")


def _add(action: str) -> str:
    return (
        "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
        f"SELECT r.tenant_id, r.id, 'secrets_egress', '{action}', 'all' FROM roles r WHERE r.id = 'builder' "
        "AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = r.tenant_id "
        f"AND p.role_id = r.id AND p.area = 'secrets_egress' AND p.action = '{action}')"
    )


REMOVE = (
    "DELETE FROM role_permissions WHERE role_id = 'builder' AND area = 'secrets_egress' "
    "AND action IN ('create', 'edit', 'delete')"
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
