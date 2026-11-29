"""`install.manage` only in the install's own account, and no tenant id the install reserves

The install right (changing the shared default model every account may call) belongs to the Owner of the install's own
account alone: the bootstrap tenant, else the development tenant on a single-tenant install, as
`ops_platform.tenants.install_account` reads it (roles page, E59). The catalogue's Owner no longer carries the cell, so
every other account's stored row is removed here and the install account's is written when missing. Ids starting with
`_` name the install's own scopes (`ops_service_kit.tenancy`), so the upgrade stops naming any stored tenant that has
one and adds a check constraint refusing them. Every policed table it reads or writes has its isolation policy set aside
(`backfill_ddl`), so it sees every tenant's rows, and each tenant's permission version rises so the next token carries
the new grid. The downgrade puts the cell back on every Owner, as the revision before held it, and drops the constraint.

Revision ID: 20261128_1200_install_right
Revises: 20261125_1300_install_owner
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

from ops_identity.fastapi import DEV_TENANT
from ops_service_kit.settings import Settings
from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261128_1200_install_right"
down_revision = "20261125_1300_install_owner"
branch_labels = None
depends_on = None

CHAIN = "platform"
CHECK = "ck_tenants_id_not_reserved"
# SUBSTRING rather than LIKE: `_` is LIKE's one-character wildcard on both databases.
NOT_RESERVED = "SUBSTRING(id, 1, 1) <> '_'"

RESERVED = "SELECT id FROM tenants WHERE SUBSTRING(id, 1, 1) = '_' ORDER BY id"
REMOVE_ELSEWHERE = "DELETE FROM role_permissions WHERE area = 'install' AND action = 'manage' AND tenant_id <> :t"
REMOVE_ALL = "DELETE FROM role_permissions WHERE area = 'install' AND action = 'manage'"
# An Owner with no stored rows reads as the catalogue's seed; writing only the install cell would drop
# workspace.manage from it, so its seed cell is written first.
SEED_OWNER = (
    "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
    "SELECT r.tenant_id, r.id, 'workspace', 'manage', 'all' FROM roles r WHERE r.id = 'owner' AND r.tenant_id = :t "
    "AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = r.tenant_id AND p.role_id = r.id)"
)
ADD_INSTALL = (
    "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
    "SELECT r.tenant_id, r.id, 'install', 'manage', 'all' FROM roles r WHERE r.id = 'owner' AND r.tenant_id = :t "
    "AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = r.tenant_id "
    "AND p.role_id = r.id AND p.area = 'install' AND p.action = 'manage')"
)
ADD_EVERY = (
    "INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) "
    "SELECT r.tenant_id, r.id, 'install', 'manage', 'all' FROM roles r WHERE r.id = 'owner' "
    "AND NOT EXISTS (SELECT 1 FROM role_permissions p WHERE p.tenant_id = r.tenant_id "
    "AND p.role_id = r.id AND p.area = 'install' AND p.action = 'manage')"
)
BUMP = "UPDATE tenants SET permission_version = permission_version + 1"


def _install_account() -> str | None:
    # As `ops_platform.tenants.install_account` reads it on the day of this revision.
    s = Settings()
    if s.bootstrap_tenant_id:
        return s.bootstrap_tenant_id
    return DEV_TENANT if s.tenancy_mode == "single" else None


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


def upgrade() -> None:
    bind = op.get_bind()
    before, after = backfill_ddl(_policed(), bind.dialect.name, chain=CHAIN, kind="tenant")
    for statement in before:
        op.execute(statement)
    # Read with the policy set aside: under it the migrator sees no tenant's rows and the check would always pass. A
    # script written offline has no rows to read; the constraint added below refuses the same rows when it runs.
    online = not context.is_offline_mode()
    if online and (reserved := [str(r[0]) for r in bind.execute(sa.text(RESERVED))]):
        raise RuntimeError(
            f"tenants {', '.join(reserved)} start with '_', which is reserved for the install's own scopes; rename "
            "or remove them before upgrading"
        )
    install = _install_account()
    if install is None:
        op.execute(REMOVE_ALL)
    else:
        for statement in (REMOVE_ELSEWHERE, SEED_OWNER, ADD_INSTALL):
            op.execute(sa.text(statement).bindparams(t=install))
    op.execute(BUMP)
    for statement in after:
        op.execute(statement)
    op.create_check_constraint(CHECK, "tenants", sa.text(NOT_RESERVED))


def downgrade() -> None:
    op.drop_constraint(CHECK, "tenants", type_="check")
    bind = op.get_bind()
    before, after = backfill_ddl(_policed(), bind.dialect.name, chain=CHAIN, kind="tenant")
    for statement in (*before, ADD_EVERY, BUMP, *after):
        op.execute(statement)
