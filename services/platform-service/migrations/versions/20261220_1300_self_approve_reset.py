"""policies: store self-approval false at every tenant default and every team that stored a value

Approve own requests is a role cell from 1.2.0 (Approvals · decide, Admin only), and teams that turned self-approval
on are reset to Admin only (owner, 23 November). `requesterMayDecide` is no longer read by 1.2.0 code, but a rolled
back tools-service or console still reads it, so the value is stored false rather than deleted: a deleted value
would read 1.1.0's default, on, and give self-approval to everyone. Per tenant this stores false at the workspace `*`
entry (also for a tenant that stored nothing) and for each team that stored a value, drops the floor's self-approval
part (its app-change part stays), and writes one `policy.reset` audit entry per team reset and one per tenant
default, with actor `migration:<revision>`. A second run finds every value false and writes nothing. The upgrade
is set-based SQL per dialect, so it renders as offline SQL for a DBA; an audit entry's id is made by the database
from the revision, tenant, key and time of the run. The downgrade puts back each value from its audit entries,
online only.

Revision ID: 20261220_1300_self_approve_reset
Revises: 20261220_1200_self_approval_cell
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import sqlalchemy as sa
from alembic import op

from ops_service_kit.ids import now_iso
from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261220_1300_self_approve_reset"
down_revision = "20261220_1200_self_approval_cell"
branch_labels = None
depends_on = None

ACTOR = f"migration:{revision}"
KEY = "requesterMayDecide"
FLOOR = "approvalsFloor"
POLICED = ("tenants", "teams", "policies", "audit_entries")

audit_entries = sa.table(
    "audit_entries",
    sa.column("id", sa.String),
    sa.column("tenant_id", sa.String),
    sa.column("team_id", sa.String),
    sa.column("actor", sa.String),
    sa.column("action", sa.String),
    sa.column("target_kind", sa.String),
    sa.column("target_id", sa.String),
    sa.column("request_id", sa.String),
    sa.column("at", sa.String),
    sa.column("detail", sa.JSON),
)
policies = sa.table(
    "policies",
    sa.column("tenant_id", sa.String),
    sa.column("key", sa.String),
    sa.column("value", sa.JSON),
    sa.column("updated_by", sa.String),
    sa.column("updated_at", sa.String),
)


def _json(raw: Any) -> Any:
    return json.loads(raw) if isinstance(raw, str) else raw


def _policed(names: tuple[str, ...]) -> list[sa.Table]:
    md = sa.MetaData()
    key = {"tenants": sa.Column("id", sa.String(64), primary_key=True)}
    return [sa.Table(n, md, key.get(n, sa.Column("tenant_id", sa.String(64))), info=TENANT_SCOPED) for n in names]


def _every_tenant(c: sa.Connection, work: Callable[[sa.Connection], None]) -> None:
    """`work` over every tenant's rows. A deploy migrates with no tenant context, and on SQL Server the security
    policies show such a login no row, so without this the revision would find nothing and change nothing; each policed
    table's policy is set aside for the transaction and put back (`backfill_ddl`)."""
    before, after = backfill_ddl(_policed(POLICED), c.dialect.name, chain="platform", kind="tenant")
    for statement in before:
        c.execute(sa.text(statement))
    work(c)
    for statement in after:
        c.execute(sa.text(statement))


def audit_id(dialect: str, at: str, *parts: str) -> str:
    """An audit id the database makes from `parts` (SQL expressions): `aud_` and 24 hex characters of their MD5.
    With the revision and the run's time, since a downgrade keeps the audit entries and a later upgrade writes
    new ones."""
    joined = ", ':', ".join([f"'{revision}'", *parts, f"'{at}'"])
    if dialect == "mssql":
        return f"CONCAT('aud_', LOWER(SUBSTRING(CONVERT(VARCHAR(64), HASHBYTES('MD5', CONCAT({joined})), 2), 1, 24)))"
    return f"CONCAT('aud_', SUBSTRING(md5(CONCAT({joined})) FROM 1 FOR 24))"


AUDIT = (
    "INSERT INTO audit_entries (id, tenant_id, team_id, actor, action, target_kind, target_id, request_id, at, detail)"
)


def _postgres(at: str) -> list[str]:
    # With json_each and json_object_agg, as 0099_review_asker_is_person does, so no JSONB operator is needed. A
    # stored value as an object of team parts: an object as it is, a plain true or false (stored before the key was
    # per team) as the workspace's own `*` part, anything else as no parts. The floor is read only as an object.
    parts = (
        "(CASE json_typeof(p.value) WHEN 'object' THEN p.value"
        " WHEN 'boolean' THEN json_build_object('*', p.value) ELSE '{}'::json END)"
    )
    floor = "(CASE WHEN json_typeof(p.value) = 'object' THEN p.value END)"
    is_false = "(json_typeof(e.value) = 'boolean' AND e.value::text = 'false')"
    has_default = f"EXISTS (SELECT 1 FROM json_each({parts}) s WHERE s.key = '*')"
    unchanged = (
        f"(json_typeof(p.value) = 'object' AND {has_default}"
        f" AND NOT EXISTS (SELECT 1 FROM json_each({parts}) e WHERE NOT {is_false}))"
    )
    has_key = f"EXISTS (SELECT 1 FROM json_each({floor}) k WHERE k.key = '{KEY}')"
    cut = (
        f"(SELECT COALESCE(json_object_agg(e.key, e.value), '{{}}'::json) FROM json_each({floor}) e"
        f" WHERE e.key <> '{KEY}')"
    )
    reset = (
        f"(SELECT json_object_agg(x.k, false) FROM (SELECT e.key AS k FROM json_each({parts}) e WHERE e.key <> '*'"
        " UNION ALL SELECT '*') x)"
    )
    fixed = f"'{ACTOR}', 'policy.reset', 'policy'"
    return [
        f"{AUDIT} SELECT {audit_id('postgresql', at, 'p.tenant_id', 'e.key')}, p.tenant_id,"
        " CASE WHEN e.key <> '*' AND EXISTS (SELECT 1 FROM teams t WHERE t.id = e.key) THEN e.key END,"
        f" {fixed}, '{KEY}', '{ACTOR[:64]}', '{at}',"
        f" json_build_object('key', '{KEY}', 'team', CASE WHEN e.key = '*' THEN NULL ELSE e.key END,"
        " 'before', e.value, 'after', false)"
        f" FROM policies p CROSS JOIN LATERAL json_each({parts}) e WHERE p.key = '{KEY}' AND NOT {is_false}",
        f"{AUDIT} SELECT {audit_id('postgresql', at, 't.id', "'*'")}, t.id, NULL,"
        f" {fixed}, '{KEY}', '{ACTOR[:64]}', '{at}',"
        f' CAST(\'{{"key": "{KEY}", "team": null, "before": null, "after": false}}\' AS JSON)'
        f" FROM tenants t WHERE NOT EXISTS (SELECT 1 FROM policies p WHERE p.tenant_id = t.id AND p.key = '{KEY}'"
        f" AND {has_default})",
        f"{AUDIT} SELECT {audit_id('postgresql', at, 'p.tenant_id', f"'{FLOOR}'")}, p.tenant_id,"
        f" NULL, {fixed}, '{FLOOR}', '{ACTOR[:64]}', '{at}',"
        f" json_build_object('key', '{FLOOR}', 'team', NULL, 'before', p.value, 'after', {cut})"
        f" FROM policies p WHERE p.key = '{FLOOR}' AND {has_key}",
        f"UPDATE policies p SET value = {reset}, updated_by = '{ACTOR}', updated_at = '{at}'"
        f" WHERE p.key = '{KEY}' AND NOT {unchanged}",
        f"INSERT INTO policies (tenant_id, key, value, updated_by, updated_at) SELECT t.id, '{KEY}',"
        f" CAST('{{\"*\": false}}' AS JSON), '{ACTOR}', '{at}' FROM tenants t"
        f" WHERE NOT EXISTS (SELECT 1 FROM policies p WHERE p.tenant_id = t.id AND p.key = '{KEY}')",
        f"UPDATE policies p SET value = {cut}, updated_by = '{ACTOR}', updated_at = '{at}'"
        f" WHERE p.key = '{FLOOR}' AND {has_key}",
    ]


def _mssql(at: str) -> list[str]:
    # The same parts as on PostgreSQL; OPENJSON reads an object's members, type 3 a boolean, 5 an object.
    # A stored value only as an object (ISJSON's OBJECT test, as ops_store.dialect does), else NULL: OPENJSON reads
    # no row from NULL and JSON_MODIFY returns NULL, so a plain true or false never reaches either. SQL Server does
    # not promise to test a WHERE clause's parts in order, so the guard sits inside each call, not beside it.
    is_object = "(ISJSON(p.value, OBJECT) = 1)"
    doc = f"(CASE WHEN {is_object} THEN p.value END)"
    parts = (
        f"(CASE WHEN {is_object} THEN p.value"
        " WHEN LTRIM(RTRIM(p.value)) IN ('true', 'false') THEN CONCAT('{\"*\": ', LTRIM(RTRIM(p.value)), '}')"
        " ELSE '{}' END)"
    )
    is_false = "(e.[type] = 3 AND e.[value] = 'false')"
    as_json = (
        "(CASE e.[type] WHEN 0 THEN 'null'"
        " WHEN 1 THEN CONCAT('\"', STRING_ESCAPE(e.[value], 'json'), '\"') ELSE e.[value] END)"
    )
    name = "CONCAT('\"', STRING_ESCAPE(e.[key], 'json'), '\"')"
    unchanged = (
        f"({is_object} AND EXISTS (SELECT 1 FROM OPENJSON({doc}) s WHERE s.[key] = '*')"
        f" AND NOT EXISTS (SELECT 1 FROM OPENJSON({doc}) e WHERE NOT (e.[type] = 3 AND e.[value] = 'false')))"
    )
    has_key = f"EXISTS (SELECT 1 FROM OPENJSON({doc}) k WHERE k.[key] = '{KEY}')"
    fixed = f"'{ACTOR}', 'policy.reset', 'policy'"
    return [
        f"{AUDIT} SELECT {audit_id('mssql', at, 'p.tenant_id', 'e.[key]')}, p.tenant_id,"
        # OPENJSON's key column has a collation of its own, so the comparison with a table column names one.
        " CASE WHEN e.[key] <> '*' AND EXISTS (SELECT 1 FROM teams t WHERE t.id = e.[key] COLLATE DATABASE_DEFAULT)"
        " THEN e.[key] END,"
        f" {fixed}, '{KEY}', '{ACTOR[:64]}', '{at}',"
        f" CONCAT('{{\"key\": \"{KEY}\", \"team\": ', CASE WHEN e.[key] = '*' THEN 'null' ELSE {name} END,"
        f" ', \"before\": ', {as_json}, ', \"after\": false}}')"
        f" FROM policies p CROSS APPLY OPENJSON({parts}) e WHERE p.[key] = '{KEY}' AND NOT {is_false}",
        f"{AUDIT} SELECT {audit_id('mssql', at, 't.id', "'*'")}, t.id, NULL,"
        f" {fixed}, '{KEY}', '{ACTOR[:64]}', '{at}',"
        f' \'{{"key": "{KEY}", "team": null, "before": null, "after": false}}\''
        f" FROM tenants t WHERE NOT EXISTS (SELECT 1 FROM policies p CROSS APPLY OPENJSON({parts}) s"
        f" WHERE p.tenant_id = t.id AND p.[key] = '{KEY}' AND s.[key] = '*')",
        f"{AUDIT} SELECT {audit_id('mssql', at, 'p.tenant_id', f"'{FLOOR}'")}, p.tenant_id, NULL,"
        f" {fixed}, '{FLOOR}', '{ACTOR[:64]}', '{at}',"
        f' CONCAT(\'{{"key": "{FLOOR}", "team": null, "before": \', p.value, \', "after": \','
        f" JSON_MODIFY({doc}, '$.{KEY}', NULL), '}}')"
        f" FROM policies p WHERE p.[key] = '{FLOOR}' AND {is_object} AND {has_key}",
        f"UPDATE p SET value = CONCAT('{{', CONCAT_WS(', ',"
        f" (SELECT STRING_AGG(CAST(CONCAT({name}, ': false') AS NVARCHAR(MAX)), ', ')"
        f" FROM OPENJSON({parts}) e WHERE e.[key] <> '*'), '\"*\": false'), '}}'), updated_by = '{ACTOR}',"
        f" updated_at = '{at}' FROM policies p WHERE p.[key] = '{KEY}' AND NOT {unchanged}",
        f"INSERT INTO policies (tenant_id, [key], value, updated_by, updated_at) SELECT t.id, '{KEY}',"
        f" '{{\"*\": false}}', '{ACTOR}', '{at}' FROM tenants t"
        f" WHERE NOT EXISTS (SELECT 1 FROM policies p WHERE p.tenant_id = t.id AND p.[key] = '{KEY}')",
        f"UPDATE p SET value = JSON_MODIFY({doc}, '$.{KEY}', NULL), updated_by = '{ACTOR}', updated_at = '{at}'"
        f" FROM policies p WHERE p.[key] = '{FLOOR}' AND {is_object} AND {has_key}",
    ]


def statements(dialect: str, at: str) -> list[str]:
    """The upgrade's writes, in order: the audit entries (team parts reset, tenant defaults added, floors cut), then
    the values stored false, the defaults added, and the floors' self-approval part dropped."""
    return _mssql(at) if dialect == "mssql" else _postgres(at)


def writes(dialect: str, at: str) -> list[str]:
    """The writes run with each policed table's isolation set aside (`backfill_ddl`), since a deploy migrates with
    no tenant context and SQL Server's security policies would show it no row."""
    before, after = backfill_ddl(_policed(POLICED), dialect, chain="platform", kind="tenant")
    return [*before, *statements(dialect, at), *after]


def reset(c: sa.Connection) -> None:
    """The upgrade's writes on `c`, for a second run."""
    for statement in writes(c.dialect.name, now_iso()):
        c.execute(sa.text(statement))


def upgrade() -> None:
    for statement in writes(op.get_bind().dialect.name, now_iso()):
        op.execute(statement)


def downgrade() -> None:
    """Each value goes back from this revision's audit entries: a team's part, the workspace default (removed when
    the tenant stored none), and the floor as it was. The audit entries stay, since the audit log is append-only."""
    _every_tenant(op.get_bind(), _put_back)


def _put_back(c: sa.Connection) -> None:
    rows = c.execute(
        sa.text("SELECT tenant_id, target_id, detail FROM audit_entries WHERE actor = :a"), {"a": ACTOR}
    ).all()
    for tenant in sorted({r[0] for r in rows}):
        mine = [(_json(d).get("team"), target, _json(d)) for t, target, d in rows if t == tenant]
        for _team, target, detail in mine:
            if target == FLOOR:
                c.execute(
                    policies.update()
                    .where(policies.c.tenant_id == tenant, policies.c.key == FLOOR)
                    .values(value=detail["before"])
                )
        current = c.execute(
            sa.select(policies.c.value).where(policies.c.tenant_id == tenant, policies.c.key == KEY)
        ).first()
        if current is None:
            continue
        value: dict[str, Any] = dict(_json(current[0]))
        for team, target, detail in mine:
            if target != KEY:
                continue
            slot = team or "*"
            if detail["before"] is None:
                value.pop(slot, None)
            else:
                value[slot] = detail["before"]
        if value:
            c.execute(
                policies.update().where(policies.c.tenant_id == tenant, policies.c.key == KEY).values(value=value)
            )
        else:
            c.execute(policies.delete().where(policies.c.tenant_id == tenant, policies.c.key == KEY))
