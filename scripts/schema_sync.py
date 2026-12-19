# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# asyncpg ships without type information.
"""Can `make up` migrate the stack's database in place? It always migrates and never drops data on its own (owner:
"Always migrate"): a chain behind this checkout's head is migrated forward, and a chain the database holds at
a revision this checkout does not have (another session's newer code, or an edited migration) stops `make up` with
the chain named and the fix, because migrating it would be guessing.

A version table holds only the head, so a database migrated before a revision was moved to follow others, and one
built after the move, record the same row. What tells them apart is a record of the revisions that ran: after each
`make migrate` the script keeps it in a comment on the chain's version table (`ops-applied-revisions: a,b,c`; the
database's own, so every checkout sees it and `make reset-db` drops it with the rest). `make up` stops when this
checkout's chain puts a revision before one the record lists and the record lacks it: the database never ran it.
A first record is written only for a chain the migrate built from empty (`--begin` notes which chains were empty).
A database migrated before the record existed is marked `unverified` instead: it cannot be judged, `make up` warns on
every run, and only `make reset-db` ends the warning. The record lives in PostgreSQL comments, so staging, customer
installs and SQL Server do not have it, and a restore that drops comments (`pg_dump --no-comments`, a data-only copy)
loses it and leaves the database in the unverified state.

  uv run python scripts/schema_sync.py <database url>           # 0: every chain at or behind its head; 4: one ahead
                                                                # 5: one never ran a revision its chain now precedes
  uv run python scripts/schema_sync.py <database url> --begin   # before a migrate: note the chains that are empty
  uv run python scripts/schema_sync.py <database url> --note    # after a migrate: record what ran (make migrate)
  uv run python scripts/schema_sync.py <database url> --reset --confirmed-by-reset-db  # empty it (make reset-db only)
  uv run python scripts/schema_sync.py <database url> --create  # make the database when missing (OPS_INFRA=shared)
  uv run python scripts/schema_sync.py <database url> --recorded  # each chain's recorded revision, one line each

Each service keeps its own chain and version table in the one database. The reset drops the whole database rather
than one service's objects: the chains share roles, policies and functions, and their DDL runs in order only from an
empty database. The services' dev seeds fill it again when they start. Callers stop every service on the database
first; the drop uses FORCE. Only `make reset-db` (or `make up RESET=1`) calls it.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Set
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
from alembic.config import Config
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parents[1]
# (service, directory, version table) in the order `make migrate` applies them.
CHAINS = (
    ("agents", "services/agents-service", "alembic_version"),
    ("tools", "services/tools-service", "alembic_version_tools"),
    ("models", "services/models-service", "alembic_version_models"),
    ("kb", "services/kb-service", "alembic_version_kb"),
    ("platform", "services/platform-service", "alembic_version_platform"),
    ("files", "services/files-service", "alembic_version_files"),
    # After files: files_0006 drops the tables documents_0001 makes again on its side.
    ("documents", "services/documents-service", "alembic_version_documents"),
)
# The tests' and use cases' databases are made and dropped by their own runners.
REFUSED = ("ops_test", "ops_usecase")
# The only flag `make reset-db` passes, after its yes prompt: a reset of any other database is refused without it.
CONFIRMED = "--confirmed-by-reset-db"


def own_shared_database(name: str) -> None:
    """OPS_INFRA=shared: an offset stack's database is ops_runtime_<offset>; the default stack's ops_runtime and every
    other stack's database live in the same postgres and are never this stack's to create or drop."""
    offset = os.environ.get("OPS_PORT_OFFSET", "0")
    if os.environ.get("OPS_INFRA") == "shared" and not name.startswith(REFUSED) and name != f"ops_runtime_{offset}":
        raise SystemExit(
            f"schema_sync: refusing {name!r}: OPS_INFRA=shared stack at offset {offset} owns only ops_runtime_{offset}"
        )


def code_head(directory: str) -> str:
    heads = ScriptDirectory.from_config(Config(str(ROOT / directory / "alembic.ini"))).get_heads()
    return ",".join(sorted(heads))


def known(directory: str, version: str) -> bool:
    """Whether this checkout's chain has the revision the database records; a revision it lacks is ahead of it."""
    script = ScriptDirectory.from_config(Config(str(ROOT / directory / "alembic.ini")))
    try:
        for v in version.split(","):
            script.get_revision(v)
    except Exception:  # alembic raises its own errors for an unknown or ambiguous revision
        return False
    return True


@cache
def _script(directory: str) -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(ROOT / directory / "alembic.ini")))


def ancestry(directory: str, revision: str) -> set[str]:
    """The revision (or each of a comma-joined set) and every revision this checkout's chain puts before it."""
    script = _script(directory)
    return {r.revision for v in revision.split(",") for r in script.iterate_revisions(v, "base")}


class _Unverified(frozenset[str]):
    """The mark on a chain whose database was migrated before there was a record, or by a migrate that did not begin
    with `--begin`: nothing says which of the chain's revisions ran, and nothing may write down that they all did."""


UNVERIFIED = _Unverified()
# A chain's record: the revisions that ran, UNVERIFIED, or None when there is none.
Record = Set[str] | None


def holes(directory: str, record: Set[str]) -> list[str]:
    """The revisions this checkout's chain puts before a recorded one that the record lacks: the database never ran
    them. A recorded revision this checkout does not have is ahead of it, which `known` reports, so it adds nothing."""
    before: set[str] = set()
    for revision in record:
        try:
            before |= ancestry(directory, revision)
        except Exception:  # alembic raises its own errors for an unknown revision
            continue
    return sorted(before - record)


def _offset_args() -> str:
    """The make arguments that name this stack when it is not the default one."""
    offset = os.environ.get("OPS_PORT_OFFSET", "0")
    shared = " OPS_INFRA=shared" if os.environ.get("OPS_INFRA") == "shared" else ""
    return (f" OPS_PORT_OFFSET={offset}" if offset not in ("", "0") else "") + shared


def _skipped(service: str, have: str, lost: list[str]) -> list[str]:
    shown = ", ".join(lost[:8]) + (f" and {len(lost) - 8} more" if len(lost) > 8 else "")
    return [
        f"schema_sync: {service} database is at {have} but never ran {shown}, which this checkout's chain puts before "
        "it (a revision was moved to follow them after this database ran it). The tables lack what they add.",
        f"  This machine's stack: make reset-db{_offset_args()} rebuilds it from the chains and deletes its data.",
        "  Staging: make stg-db-reset CONFIRM=staging (docs/deploy/fly-staging.md). Any other shared database: apply "
        "those revisions' changes by hand (alembic will not run them, the database is already past them), or "
        "rebuild it.",
    ]


def judge(
    db: dict[str, str | None],
    records: dict[str, Record],
    chains: tuple[tuple[str, str, str], ...] = CHAINS,
) -> tuple[int, list[str]]:
    """(exit code, lines) for the recorded revisions `db` and the records of what ran: 0 in sync or behind, 4 a chain
    ahead of this checkout, 5 a chain whose database never ran a revision the chain now puts before its head."""
    code, lines, unrecorded, unverified = 0, [], [], []
    for service, directory, table in chains:
        head, have = code_head(directory), db.get(table)
        if have is None:
            continue
        if have != head and not known(directory, have):
            lines.append(
                f"schema_sync: {service} database at {have}, which this checkout's chain does not have (code at "
                f"{head}). It was migrated by newer code or an edited migration. Check out code that has it, or wipe "
                "the database with make reset-db."
            )
            code = max(code, 4)
            continue
        record = records.get(table)
        if record is not None and (lost := holes(directory, record)):
            lines += _skipped(service, have, lost)
            code = 5
            continue
        if isinstance(record, _Unverified):
            unverified.append(service)
        # A record that stops short of the recorded head (another checkout's older code, or a migrate that did not
        # note it) cannot say whether the revisions after it ran or were skipped.
        elif record is None or not all(h in record for h in have.split(",")):
            unrecorded.append(service)
        if have != head:
            lines.append(f"schema_sync: {service} database at {have}, code at {head}; make up migrates it forward")
    if unverified:
        lines.append(
            f"schema_sync: nothing verifies which revisions {', '.join(unverified)} ran (it was migrated before the "
            "record existed), so a revision moved after it ran cannot be found. A service that fails on a missing "
            f"column means make reset-db{_offset_args()}; this warning stays until then."
        )
    if unrecorded:
        lines.append(
            f"schema_sync: the record of the revisions {', '.join(unrecorded)} ran is missing or behind the database "
            "(make migrate brings it up to date), so a revision moved after this database ran it cannot be found."
        )
    return code, lines


def noted(
    db: dict[str, str | None],
    records: dict[str, Record],
    empty_before: Set[str],
    chains: tuple[tuple[str, str, str], ...] = CHAINS,
) -> tuple[int, list[str], dict[str, Set[str]]]:
    """(exit code, lines, the records to write) after a migrate. A chain with a record gains the revisions up to its
    recorded head, unless the record shows the database skipped one: that is reported and never written over. A chain
    with no record gets its first one only when it was in `empty_before` (this migrate built it from nothing, so every
    ancestor ran); otherwise it is marked UNVERIFIED, because the revisions it ran before the record existed are
    unknown and writing them all down would hide a skipped one for good. A mark is never replaced."""
    code, lines, write = 0, [], {}
    for service, directory, table in chains:
        have = db.get(table)
        if have is None or not known(directory, have):
            continue
        record = records.get(table)
        if isinstance(record, _Unverified):
            continue
        if record is None:
            write[table] = ancestry(directory, have) if table in empty_before else UNVERIFIED
        elif lost := holes(directory, record):
            lines += _skipped(service, have, lost)
            code = 5
        elif (now := record | ancestry(directory, have)) != record:
            write[table] = now
    return code, lines, write


def _dsn(url: str) -> tuple[str, str]:
    """(an asyncpg DSN for `url`, the database name)."""
    plain = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    return plain, urlsplit(plain).path.lstrip("/")


async def recorded(url: str) -> dict[str, str | None]:
    dsn, _ = _dsn(url)
    found: dict[str, str | None] = {}
    try:
        c = await asyncpg.connect(dsn)
    except asyncpg.InvalidCatalogNameError:
        return {table: None for _, _, table in CHAINS}
    try:
        for _, _, table in CHAINS:
            exists = await c.fetchval("SELECT to_regclass($1) IS NOT NULL", f"public.{table}")
            rows = await c.fetch(f"SELECT version_num FROM {table}") if exists else []  # noqa: S608
            found[table] = ",".join(sorted(str(r[0]) for r in rows)) or None
    finally:
        await c.close()
    return found


RECORD = "ops-applied-revisions: "
# The database's own comment between `--begin` and `--note`: the chains that held no revision when the migrate began.
BEGAN = "ops-migrating-from-empty: "
MARK = "unverified"


async def read_records(url: str) -> dict[str, Record]:
    """Each chain's record of the revisions that ran, kept in a comment on its version table; None where none."""
    dsn, _ = _dsn(url)
    found: dict[str, Record] = {table: None for _, _, table in CHAINS}
    try:
        c = await asyncpg.connect(dsn)
    except asyncpg.InvalidCatalogNameError:
        return found
    try:
        for _, _, table in CHAINS:
            text = await c.fetchval("SELECT obj_description(to_regclass($1), 'pg_class')", f"public.{table}")
            if text and text.startswith(RECORD):
                body = text[len(RECORD) :]
                found[table] = UNVERIFIED if body == MARK else {r for r in body.split(",") if r}
    finally:
        await c.close()
    return found


async def write_record(url: str, records: dict[str, Set[str]]) -> None:
    """Keep each chain's record in the comment on its version table, which must exist."""
    dsn, _ = _dsn(url)
    c = await asyncpg.connect(dsn)
    try:
        for table, revisions in records.items():
            body = MARK if isinstance(revisions, _Unverified) else ",".join(sorted(revisions))
            literal = await c.fetchval("SELECT quote_literal($1::text)", RECORD + body)
            ident = await c.fetchval("SELECT quote_ident($1::text)", table)
            await c.execute(f"COMMENT ON TABLE public.{ident} IS {literal}")
    finally:
        await c.close()


async def _began(c: asyncpg.Connection) -> str | None:
    """The `--begin` note on the database, or None when there is none (a comment that is not ours is left alone)."""
    text = await c.fetchval(
        "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = current_database()"
    )
    return text[len(BEGAN) :] if text and text.startswith(BEGAN) else None


async def _write_began(c: asyncpg.Connection, text: str | None) -> None:
    """Replace our note on the database (None removes it); a comment that is not ours is never touched."""
    other = await c.fetchval(
        "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = current_database()"
    )
    if other and not other.startswith(BEGAN):
        return
    ident = await c.fetchval("SELECT quote_ident(current_database())")
    literal = "NULL" if text is None else await c.fetchval("SELECT quote_literal($1::text)", BEGAN + text)
    await c.execute(f"COMMENT ON DATABASE {ident} IS {literal}")


async def begin(url: str, db: dict[str, str | None], records: dict[str, Record]) -> None:
    """Before a migrate: note which chains are empty, so `--note` can tell a chain this migrate built from nothing
    from one that was migrated before. Written on the database, so it survives from one make recipe line to the next."""
    dsn, _ = _dsn(url)
    try:
        c = await asyncpg.connect(dsn)
    except asyncpg.InvalidCatalogNameError:
        return
    try:
        empty = [table for _, _, table in CHAINS if db.get(table) is None and records.get(table) is None]
        await _write_began(c, ",".join(empty))
    finally:
        await c.close()


async def end_of_migrate(url: str) -> set[str]:
    """The chains `--begin` found empty; the note is cleared, so one migrate's answer is never used by the next."""
    dsn, _ = _dsn(url)
    try:
        c = await asyncpg.connect(dsn)
    except asyncpg.InvalidCatalogNameError:
        return set()
    try:
        text = await _began(c)
        await _write_began(c, None)
    finally:
        await c.close()
    return {t for t in (text or "").split(",") if t}


async def reset(url: str, confirmed: bool = False) -> None:
    dsn, name = _dsn(url)
    if not name:
        raise SystemExit("schema_sync: refusing to reset a database with no name")
    if name.startswith(REFUSED):
        raise SystemExit(f"schema_sync: refusing to reset {name!r}; its runner owns it")
    if not confirmed:
        raise SystemExit(
            f"schema_sync: refusing to reset {name!r}: only make reset-db, after its yes prompt, resets it"
        )
    own_shared_database(name)
    admin = await asyncpg.connect(dsn.rsplit("/", 1)[0] + "/postgres")
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{name}"')
    finally:
        await admin.close()
    print(f"schema_sync: {name} dropped and recreated empty; make migrate builds it from the chains")


async def create(url: str) -> None:
    """Make the database when it is missing; one that exists is left alone. Only an offset stack's own
    ops_runtime_<offset> on the shared postgres goes through here."""
    dsn, name = _dsn(url)
    if not name or name.startswith(REFUSED):
        raise SystemExit(f"schema_sync: refusing to create {name!r}; its runner owns it")
    own_shared_database(name)
    admin = await asyncpg.connect(dsn.rsplit("/", 1)[0] + "/postgres")
    try:
        if not await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            await admin.execute(f'CREATE DATABASE "{name}"')
            print(f"schema_sync: created {name}")
    finally:
        await admin.close()


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    url = sys.argv[1]
    if "--create" in sys.argv[2:]:
        asyncio.run(create(url))
        return 0
    if "--reset" in sys.argv[2:]:
        asyncio.run(reset(url, CONFIRMED in sys.argv[2:]))
        return 0
    db = asyncio.run(recorded(url))
    if "--recorded" in sys.argv[2:]:
        # What `stack.sh note-migrations` compares from one migrate to the next.
        print("\n".join(f"{table}={db[table] or '-'}" for _, _, table in CHAINS))
        return 0
    records = asyncio.run(read_records(url))
    if "--begin" in sys.argv[2:]:
        try:
            asyncio.run(begin(url, db, records))
        except (OSError, asyncpg.PostgresError) as e:
            # Without the note, `--note` marks every chain without a record unverified: a warning, never a false pass.
            print(f"schema_sync: could not note which chains are empty: {e}")
        return 0
    if "--note" in sys.argv[2:]:
        try:
            code, lines, write = noted(db, records, asyncio.run(end_of_migrate(url)))
            if write:
                asyncio.run(write_record(url, write))
        except (OSError, asyncpg.PostgresError) as e:
            # A record that cannot be written leaves the database as migrated; the next migrate marks it unverified.
            code, lines = 0, [f"schema_sync: could not record the revisions that ran: {e}"]
        if lines:
            print("\n".join(lines))
        return code
    code, lines = judge(db, records)
    if lines:
        print("\n".join(lines))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
