"""the cells for documents, decks and sheets, given to every role that uploads files

The `written` area is new. A role holding `files.create` could write documents, so it gains the area's four cells:
`view`, `edit` and `delete` at `own`, `create` at `all`. A changed tenant's permission version rises once, so tokens
signed before this are read again.

Revision ID: 20261227_0100_written_cells
Revises: 20261222_0200_risk_handover
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261227_0100_written_cells"
down_revision = "20261222_0200_risk_handover"
branch_labels = None
depends_on = None

CHAIN = "platform"
CELLS = (("view", "own"), ("create", "all"), ("edit", "own"), ("delete", "own"))


def _over_every_tenant(dialect: str, statements: list[str]) -> list[str]:
    """`statements` with each policed table's isolation set aside (`backfill_ddl`), since a deploy migrates with no
    tenant context and SQL Server's security policies would show it no row."""
    md = sa.MetaData()
    key = {"tenants": sa.Column("id", sa.String(64), primary_key=True)}
    policed = [
        sa.Table(n, md, key.get(n, sa.Column("tenant_id", sa.String(64))), info=TENANT_SCOPED)
        for n in ("tenants", "role_permissions")
    ]
    before, after = backfill_ddl(policed, dialect, chain=CHAIN, kind="tenant")
    return [*before, *statements, *after]


def _without(action: str) -> str:
    """The roles that hold `files.create` and not this `written` cell."""
    return (
        "FROM role_permissions p WHERE p.area = 'files' AND p.action = 'create' AND NOT EXISTS ("
        "SELECT 1 FROM role_permissions r WHERE r.tenant_id = p.tenant_id AND r.role_id = p.role_id "
        f"AND r.area = 'written' AND r.action = '{action}')"
    )


def grants(dialect: str) -> list[str]:
    """The four cells to every role in `_without`, as plain SQL so the revision renders for a DBA bundle. The version
    bump runs before the inserts empty what it reads."""
    bump = (
        "UPDATE tenants SET permission_version = permission_version + 1"
        f" WHERE id IN (SELECT p.tenant_id {_without('view')})"
    )
    inserts = [
        "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
        f"SELECT p.tenant_id, p.role_id, 'written', '{action}', '{scope}' {_without(action)}"
        for action, scope in CELLS
    ]
    return _over_every_tenant(dialect, [bump, *inserts])


def revokes(dialect: str) -> list[str]:
    return _over_every_tenant(
        dialect,
        [
            "UPDATE tenants SET permission_version = permission_version + 1"
            " WHERE id IN (SELECT tenant_id FROM role_permissions WHERE area = 'written')",
            "DELETE FROM role_permissions WHERE area = 'written'",
        ],
    )


def upgrade() -> None:
    for statement in grants(op.get_bind().dialect.name):
        op.execute(statement)


def downgrade() -> None:
    for statement in revokes(op.get_bind().dialect.name):
        op.execute(statement)
