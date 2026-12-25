"""policies: store self-approval false at every tenant default and every team that stored a value

Approve own requests is a role cell from 1.2.0 (Approvals · decide, Admin only), and teams that turned self-approval
on are reset to Admin only (owner, 23 November). `requesterMayDecide` is no longer read by 1.2.0 code, but a rolled
back tools-service or console still reads it, so the value is stored false rather than deleted: a deleted value
would read 1.1.0's default, on, and give self-approval to everyone. Per tenant this stores false at the workspace `*`
entry (also for a tenant that stored nothing) and for each team that stored a value, drops the floor's self-approval
part (its app-change part stays), and writes one `policy.reset` audit entry per team reset and one per tenant
default, with actor `migration:<revision>`. A second run finds every value false and writes nothing. An audit
entry's id is made by the database from the revision, tenant, key and time of the run. The downgrade puts back
each value from the latest run's audit entries, only where this revision wrote the row last, so a value a person
set since stays. A tenant whose stored value had no `*` keeps the false this revision added there, and a tenant
with no value gets it, for the same 1.1.0 default. Of a floor only the self-approval part goes back. Both ways are
set-based SQL per dialect, so they render as offline SQL for a DBA.

Revision ID: 20261220_1300_self_approve_reset
Revises: 20261220_1200_self_approval_cell
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import TENANT_SCOPED, backfill_ddl

revision = "20261220_1300_self_approve_reset"
down_revision = "20261220_1200_self_approval_cell"
branch_labels = None
depends_on = None

ACTOR = f"migration:{revision}"
KEY = "requesterMayDecide"
FLOOR = "approvalsFloor"
POLICED = ("tenants", "teams", "policies", "audit_entries")


def _policed(names: tuple[str, ...]) -> list[sa.Table]:
    md = sa.MetaData()
    key = {"tenants": sa.Column("id", sa.String(64), primary_key=True)}
    return [sa.Table(n, md, key.get(n, sa.Column("tenant_id", sa.String(64))), info=TENANT_SCOPED) for n in names]


def clock(dialect: str) -> tuple[list[str], str]:
    """(before, at): the run's time from the database, one value for every statement of a run. A script rendered
    offline runs later, and may run again after a downgrade, so a time written at render would repeat audit ids."""
    if dialect == "mssql":
        # The session keeps the value between batches, where a T-SQL variable ends with its batch.
        name = "N'ops_migration_at'"
        keep = (
            "DECLARE @at NVARCHAR(40) = CONCAT(CONVERT(NVARCHAR(23), SYSUTCDATETIME(), 126), 'Z')"
            f" EXEC sp_set_session_context {name}, @at"
        )
        return [keep], f"CAST(SESSION_CONTEXT({name}) AS NVARCHAR(40))"
    return [], "TO_CHAR(NOW() AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.MS\"Z\"')"


def audit_id(dialect: str, at: str, *parts: str) -> str:
    """An audit id the database makes from `parts` (SQL expressions): `aud_` and 24 hex characters of their MD5.
    With the revision and the run's time, since a downgrade keeps the audit entries and a later upgrade writes
    new ones."""
    joined = ", ':', ".join([f"'{revision}'", *parts, at])
    if dialect == "mssql":
        return f"CONCAT('aud_', LOWER(SUBSTRING(CONVERT(VARCHAR(64), HASHBYTES('MD5', CONCAT({joined})), 2), 1, 24)))"
    return f"CONCAT('aud_', SUBSTRING(md5(CONCAT({joined})) FROM 1 FOR 24))"


# A stored value as an object of team parts, per dialect: `_postgres` and `_mssql` say how each reads one.
PG_PARTS = (
    "(CASE json_typeof(p.value) WHEN 'object' THEN p.value"
    " WHEN 'boolean' THEN json_build_object('*', p.value) ELSE '{}'::json END)"
)
MS_PARTS = (
    "(CASE WHEN (ISJSON(p.value, OBJECT) = 1) THEN p.value"
    " WHEN LTRIM(RTRIM(p.value)) IN ('true', 'false') THEN CONCAT('{\"*\": ', LTRIM(RTRIM(p.value)), '}')"
    " ELSE '{}' END)"
)
AUDIT = (
    "INSERT INTO audit_entries (id, tenant_id, team_id, actor, action, target_kind, target_id, request_id, at, detail)"
)


def _postgres(at: str) -> list[str]:
    # With json_each and json_object_agg, as 0099_review_asker_is_person does, so no JSONB operator is needed. A
    # stored value as an object of team parts: an object as it is, a plain true or false (stored before the key was
    # per team) as the workspace's own `*` part, anything else as no parts. The floor is read only as an object.
    parts = PG_PARTS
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
        " CASE WHEN e.key <> '*' AND EXISTS (SELECT 1 FROM teams t WHERE t.tenant_id = p.tenant_id"
        " AND t.id = e.key) THEN e.key END,"
        f" {fixed}, '{KEY}', '{ACTOR[:64]}', {at},"
        f" json_build_object('key', '{KEY}', 'team', CASE WHEN e.key = '*' THEN NULL ELSE e.key END,"
        " 'before', e.value, 'after', false)"
        f" FROM policies p CROSS JOIN LATERAL json_each({parts}) e WHERE p.key = '{KEY}' AND NOT {is_false}",
        f"{AUDIT} SELECT {audit_id('postgresql', at, 't.id', "'*'")}, t.id, NULL,"
        f" {fixed}, '{KEY}', '{ACTOR[:64]}', {at},"
        f' CAST(\'{{"key": "{KEY}", "team": null, "before": null, "after": false}}\' AS JSON)'
        f" FROM tenants t WHERE NOT EXISTS (SELECT 1 FROM policies p WHERE p.tenant_id = t.id AND p.key = '{KEY}'"
        f" AND {has_default})",
        f"{AUDIT} SELECT {audit_id('postgresql', at, 'p.tenant_id', f"'{FLOOR}'")}, p.tenant_id,"
        f" NULL, {fixed}, '{FLOOR}', '{ACTOR[:64]}', {at},"
        f" json_build_object('key', '{FLOOR}', 'team', NULL, 'before', p.value, 'after', {cut})"
        f" FROM policies p WHERE p.key = '{FLOOR}' AND {has_key}",
        f"UPDATE policies p SET value = {reset}, updated_by = '{ACTOR}', updated_at = {at}"
        f" WHERE p.key = '{KEY}' AND NOT {unchanged}",
        f"INSERT INTO policies (tenant_id, key, value, updated_by, updated_at) SELECT t.id, '{KEY}',"
        f" CAST('{{\"*\": false}}' AS JSON), '{ACTOR}', {at} FROM tenants t"
        f" WHERE NOT EXISTS (SELECT 1 FROM policies p WHERE p.tenant_id = t.id AND p.key = '{KEY}')",
        f"UPDATE policies p SET value = {cut}, updated_by = '{ACTOR}', updated_at = {at}"
        f" WHERE p.key = '{FLOOR}' AND {has_key}",
    ]


def _mssql(at: str) -> list[str]:
    # The same parts as on PostgreSQL; OPENJSON reads an object's members, type 3 a boolean, 5 an object.
    # A stored value only as an object (ISJSON's OBJECT test, as ops_store.dialect does), else NULL: OPENJSON reads
    # no row from NULL and JSON_MODIFY returns NULL, so a plain true or false never reaches either. SQL Server does
    # not promise to test a WHERE clause's parts in order, so the guard sits inside each call, not beside it.
    is_object = "(ISJSON(p.value, OBJECT) = 1)"
    doc = f"(CASE WHEN {is_object} THEN p.value END)"
    parts = MS_PARTS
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
        " CASE WHEN e.[key] <> '*' AND EXISTS (SELECT 1 FROM teams t WHERE t.tenant_id = p.tenant_id"
        " AND t.id = e.[key] COLLATE DATABASE_DEFAULT)"
        " THEN e.[key] END,"
        f" {fixed}, '{KEY}', '{ACTOR[:64]}', {at},"
        f" CONCAT('{{\"key\": \"{KEY}\", \"team\": ', CASE WHEN e.[key] = '*' THEN 'null' ELSE {name} END,"
        f" ', \"before\": ', {as_json}, ', \"after\": false}}')"
        f" FROM policies p CROSS APPLY OPENJSON({parts}) e WHERE p.[key] = '{KEY}' AND NOT {is_false}",
        f"{AUDIT} SELECT {audit_id('mssql', at, 't.id', "'*'")}, t.id, NULL,"
        f" {fixed}, '{KEY}', '{ACTOR[:64]}', {at},"
        f' \'{{"key": "{KEY}", "team": null, "before": null, "after": false}}\''
        f" FROM tenants t WHERE NOT EXISTS (SELECT 1 FROM policies p CROSS APPLY OPENJSON({parts}) s"
        f" WHERE p.tenant_id = t.id AND p.[key] = '{KEY}' AND s.[key] = '*')",
        f"{AUDIT} SELECT {audit_id('mssql', at, 'p.tenant_id', f"'{FLOOR}'")}, p.tenant_id, NULL,"
        f" {fixed}, '{FLOOR}', '{ACTOR[:64]}', {at},"
        f' CONCAT(\'{{"key": "{FLOOR}", "team": null, "before": \', p.value, \', "after": \','
        f" JSON_MODIFY({doc}, '$.{KEY}', NULL), '}}')"
        f" FROM policies p WHERE p.[key] = '{FLOOR}' AND {is_object} AND {has_key}",
        f"UPDATE p SET value = CONCAT('{{', CONCAT_WS(', ',"
        f" (SELECT STRING_AGG(CAST(CONCAT({name}, ': false') AS NVARCHAR(MAX)), ', ')"
        f" FROM OPENJSON({parts}) e WHERE e.[key] <> '*'), '\"*\": false'), '}}'), updated_by = '{ACTOR}',"
        f" updated_at = {at} FROM policies p WHERE p.[key] = '{KEY}' AND NOT {unchanged}",
        f"INSERT INTO policies (tenant_id, [key], value, updated_by, updated_at) SELECT t.id, '{KEY}',"
        f" '{{\"*\": false}}', '{ACTOR}', {at} FROM tenants t"
        f" WHERE NOT EXISTS (SELECT 1 FROM policies p WHERE p.tenant_id = t.id AND p.[key] = '{KEY}')",
        f"UPDATE p SET value = JSON_MODIFY({doc}, '$.{KEY}', NULL), updated_by = '{ACTOR}', updated_at = {at}"
        f" FROM policies p WHERE p.[key] = '{FLOOR}' AND {is_object} AND {has_key}",
    ]


def statements(dialect: str, at: str) -> list[str]:
    """The upgrade's writes, in order: the audit entries (team parts reset, tenant defaults added, floors cut), then
    the values stored false, the defaults added, and the floors' self-approval part dropped."""
    return _mssql(at) if dialect == "mssql" else _postgres(at)


LATEST = f"a.actor = '{ACTOR}' AND a.at = (SELECT MAX(b.at) FROM audit_entries b WHERE b.actor = '{ACTOR}')"


def _postgres_back(at: str) -> list[str]:
    entries = (
        "(SELECT COALESCE(json_extract_path_text(a.detail, 'team'), '*') AS slot,"
        " json_extract_path(a.detail, 'before') AS part FROM audit_entries a"
        f" WHERE {LATEST} AND a.tenant_id = p.tenant_id AND a.target_id = '{KEY}')"
    )
    value = (
        f"(SELECT json_object_agg(x.k, x.v) FROM (SELECT e.key AS k, e.value AS v FROM json_each({PG_PARTS}) e"
        # An entry with no value before is the default the upgrade added: it stays false.
        f" WHERE NOT EXISTS (SELECT 1 FROM {entries} s WHERE s.slot = e.key AND json_typeof(s.part) <> 'null')"
        f" UNION ALL SELECT s.slot, s.part FROM {entries} s WHERE json_typeof(s.part) <> 'null') x)"
    )
    closed = "CAST('{\"*\": false}' AS JSON)"
    floor = "(CASE WHEN json_typeof(p.value) = 'object' THEN p.value END)"
    return [
        "UPDATE policies p SET value = (SELECT json_object_agg(x.k, x.v) FROM (SELECT e.key AS k, e.value AS v"
        f" FROM json_each({floor}) e WHERE e.key <> '{KEY}'"
        f" UNION ALL SELECT '{KEY}', json_extract_path(a.detail, 'before', '{KEY}')) x) FROM audit_entries a"
        f" WHERE {LATEST} AND a.target_id = '{FLOOR}' AND a.tenant_id = p.tenant_id AND p.key = '{FLOOR}'",
        f"UPDATE policies p SET value = COALESCE({value}, {closed})"
        f" WHERE p.key = '{KEY}' AND p.updated_by = '{ACTOR}' AND EXISTS (SELECT 1 FROM {entries} s)",
        f"INSERT INTO policies (tenant_id, key, value, updated_by, updated_at) SELECT t.id, '{KEY}',"
        f" {closed}, '{ACTOR}', {at} FROM tenants t"
        f" WHERE NOT EXISTS (SELECT 1 FROM policies p WHERE p.tenant_id = t.id AND p.key = '{KEY}')",
    ]


def _mssql_back(at: str) -> list[str]:
    # OPENJSON's key column has a binary collation of its own; every name and part takes it, so ids that differ only in
    # case stay apart and no join of two texts mixes collations, which SQL Server refuses.
    binary = "COLLATE Latin1_General_BIN2"

    def as_json(row: str) -> str:
        return (
            f"(CASE {row}.[type] WHEN 0 THEN 'null'"
            f" WHEN 1 THEN CONCAT('\"', STRING_ESCAPE({row}.[value], 'json'), '\"') ELSE {row}.[value] END) {binary}"
        )

    entries = (
        f"(SELECT COALESCE(JSON_VALUE(a.detail, '$.team'), '*') {binary} AS slot, b.[type] AS kind,"
        f" {as_json('b')} AS part FROM audit_entries a CROSS APPLY OPENJSON(a.detail) b"
        f" WHERE {LATEST} AND a.tenant_id = p.tenant_id AND a.target_id = '{KEY}' AND b.[key] = 'before')"
    )
    members = "STRING_AGG(CAST(CONCAT('\"', STRING_ESCAPE(x.k, 'json'), '\": ', x.v) AS NVARCHAR(MAX)), ', ')"
    # No member at all aggregates to NULL, and a value with no part reads as on, so it gets false at `*`.
    value = (
        f"(SELECT CONCAT('{{', COALESCE({members}, '\"*\": false'), '}}')"
        f" FROM (SELECT e.[key] {binary} AS k, {as_json('e')} AS v FROM OPENJSON({MS_PARTS}) e"
        # An entry with no value before is the default the upgrade added: it stays false.
        f" WHERE NOT EXISTS (SELECT 1 FROM {entries} s WHERE s.slot = e.[key] {binary} AND s.kind <> 0)"
        f" UNION ALL SELECT s.slot, s.part FROM {entries} s WHERE s.kind <> 0) x)"
    )
    floor = "(CASE WHEN (ISJSON(p.value, OBJECT) = 1) THEN p.value END)"
    return [
        f"UPDATE p SET value = (SELECT CONCAT('{{', {members}, '}}')"
        f" FROM (SELECT e.[key] {binary} AS k, {as_json('e')} AS v FROM OPENJSON({floor}) e WHERE e.[key] <> '{KEY}'"
        f" UNION ALL SELECT b.[key] {binary}, {as_json('b')}) x)"
        " FROM policies p JOIN audit_entries a ON a.tenant_id = p.tenant_id"
        f" CROSS APPLY OPENJSON(a.detail, '$.before') b WHERE {LATEST} AND a.target_id = '{FLOOR}'"
        f" AND p.[key] = '{FLOOR}' AND b.[key] = '{KEY}'",
        f"UPDATE p SET value = {value} FROM policies p"
        f" WHERE p.[key] = '{KEY}' AND p.updated_by = '{ACTOR}' AND EXISTS (SELECT 1 FROM {entries} s)",
        f"INSERT INTO policies (tenant_id, [key], value, updated_by, updated_at) SELECT t.id, '{KEY}',"
        f" '{{\"*\": false}}', '{ACTOR}', {at} FROM tenants t"
        f" WHERE NOT EXISTS (SELECT 1 FROM policies p WHERE p.tenant_id = t.id AND p.[key] = '{KEY}')",
    ]


def restores(dialect: str, at: str) -> list[str]:
    """The downgrade's writes, in order: the floors' self-approval part, each tenant's value with every part the
    latest run reset put back, then false at `*` for every tenant with no value, since 1.1.0 reads none as on."""
    return _mssql_back(at) if dialect == "mssql" else _postgres_back(at)


def _over_every_tenant(dialect: str, statements: list[str]) -> list[str]:
    """`statements` with each policed table's isolation set aside (`backfill_ddl`), since a deploy migrates with no
    tenant context and SQL Server's security policies would show it no row."""
    before, after = backfill_ddl(_policed(POLICED), dialect, chain="platform", kind="tenant")
    return [*before, *statements, *after]


def writes(dialect: str) -> list[str]:
    before, at = clock(dialect)
    return _over_every_tenant(dialect, [*before, *statements(dialect, at)])


def reset(c: sa.Connection) -> None:
    """The upgrade's writes on `c`, for a second run."""
    for statement in writes(c.dialect.name):
        c.execute(sa.text(statement))


def upgrade() -> None:
    for statement in writes(op.get_bind().dialect.name):
        op.execute(statement)


def downgrade() -> None:
    """The audit entries stay, since the audit log is append-only."""
    dialect = op.get_bind().dialect.name
    before, at = clock(dialect)
    for statement in _over_every_tenant(dialect, [*before, *restores(dialect, at)]):
        op.execute(statement)
