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
`--begin` notes each chain's head before a migrate and `--note` records what that migrate ran: the revisions this
checkout's chain puts between the head it began at and the head it left, and only when the record covered the head it
began at. A first record is written only for a chain the migrate built from empty. Any other chain without a record
it can trust (migrated before the record existed, by a service's own start, or by a checkout without the record) is
marked `unverified`: it cannot be judged, `make up` warns on every run, and only `make reset-db` ends the warning.
The record lives in PostgreSQL comments, so staging, customer installs and SQL Server do not have it, and a restore
that drops comments (`pg_dump --no-comments`, a data-only copy) loses it and leaves the database unverified.

  uv run python scripts/schema_sync.py <database url>           # 0: every chain at or behind its head; 4: one ahead
                                                                # 5: one never ran a revision its chain now precedes
  uv run python scripts/schema_sync.py <database url> --begin   # before a migrate: note each chain's head
  uv run python scripts/schema_sync.py <database url> --note    # after a migrate: record what ran (make migrate)
  uv run python scripts/schema_sync.py <database url> --reset --confirmed-by-reset-db  # empty it (make reset-db only)
  uv run python scripts/schema_sync.py <database url> --exists  # exit 1 when there is no such database
  uv run python scripts/schema_sync.py <database url> --create  # make the database when missing (OPS_INFRA=shared)
      --run-dir <dir>   # the offset's run folder: stop at a database another checkout used, and record this one
      --checkout <dir>  # the checkout asking (default: this script's)
      --adopt           # take the database whoever used it (ADOPT_DB=1)
  uv run python scripts/schema_sync.py <database url> --check-owner  # that stop alone: creates and records nothing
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
    """The mark on a chain whose record cannot be trusted (migrated before there was one, or by a start that does not
    note): nothing says which of the chain's revisions ran, and nothing may write down that they all did."""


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
            "(it was migrated by a start that does not note it, or by a checkout without the record), so a revision "
            "moved after this database ran it cannot be found. make migrate marks such a chain unverified; "
            f"make reset-db{_offset_args()} ends the warning."
        )
    return code, lines


def _covers(record: Set[str], head: str) -> bool:
    return all(h in record for h in head.split(","))


def noted(
    db: dict[str, str | None],
    records: dict[str, Record],
    before: dict[str, str | None],
    chains: tuple[tuple[str, str, str], ...] = CHAINS,
) -> tuple[int, list[str], dict[str, Set[str]]]:
    """(exit code, lines, the records to write) after a migrate that began with each chain at `before` (None: empty;
    a chain missing from it: not known). Only revisions alembic ran are recorded, and alembic runs the revisions this
    checkout's chain puts between the head it began at and the head it left. So a chain with a record that covers the
    head it began at gains exactly those; a record that does not cover it was left behind by a start that does not
    note (a service's own upgrade, a checkout without the record), and a revision moved in front meanwhile never ran,
    so that chain is marked UNVERIFIED. A chain with no record gets a first one only when it began empty (every
    ancestor ran); otherwise it is marked UNVERIFIED. A skip the record shows is reported and never written over, and
    a mark is never replaced."""
    code, lines, write = 0, [], {}
    for service, directory, table in chains:
        have = db.get(table)
        if have is None or not known(directory, have):
            continue
        record = records.get(table)
        if isinstance(record, _Unverified):
            continue
        if record is None:
            write[table] = ancestry(directory, have) if table in before and before[table] is None else UNVERIFIED
            continue
        if lost := holes(directory, record):
            lines += _skipped(service, have, lost)
            code = 5
            continue
        start = before.get(table)
        now: Set[str]
        if start is not None and known(directory, start) and _covers(record, start):
            now = record | (ancestry(directory, have) - ancestry(directory, start))
        elif _covers(record, have):
            now = record
        else:
            now = UNVERIFIED
        if isinstance(now, _Unverified) or now != record:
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
# The database's own comment between `--begin` and `--note`: each chain's head when the migrate began ("-": empty),
# as `table=head;table=head`.
BEGAN = "ops-migrating-from: "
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


async def begin(url: str, db: dict[str, str | None]) -> None:
    """Before a migrate: note each chain's head, so `--note` can tell which revisions this migrate ran and whether a
    chain was empty. Written on the database, so it survives from one make recipe line to the next."""
    dsn, _ = _dsn(url)
    try:
        c = await asyncpg.connect(dsn)
    except asyncpg.InvalidCatalogNameError:
        return
    try:
        await _write_began(c, ";".join(f"{table}={db.get(table) or '-'}" for _, _, table in CHAINS))
    finally:
        await c.close()


async def end_of_migrate(url: str) -> dict[str, str | None]:
    """Each chain's head when `--begin` ran (None: empty; a chain absent: not known). The note is cleared, so one
    migrate's answer is never used by the next."""
    dsn, _ = _dsn(url)
    try:
        c = await asyncpg.connect(dsn)
    except asyncpg.InvalidCatalogNameError:
        return {}
    try:
        text = await _began(c)
        await _write_began(c, None)
    finally:
        await c.close()
    before: dict[str, str | None] = {}
    for part in (text or "").split(";"):
        table, _, head = part.partition("=")
        if table:
            before[table] = None if head in ("", "-") else head
    return before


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


def last_checkout(run: Path) -> str:
    """The checkout an offset's run folder names: `db-made` (written by `--create`), else the newest run stamp
    stack.sh left ("<checkout> <commit>"), for a stack started before `db-made` recorded it. Every worktree shares
    the folder, so the files being there says nothing about who wrote them."""
    made = run / "db-made"
    if made.exists() and made.read_text().strip():
        return made.read_text().strip()
    stamps = sorted(run.glob("*.rev"), key=lambda p: p.stat().st_mtime)
    return stamps[-1].read_text().strip().rsplit(" ", 1)[0] if stamps else ""


def refusal(run: Path, checkout: Path) -> str:
    """Why an existing database at this offset is not `checkout`'s to migrate, or nothing when it is."""
    other = last_checkout(run)
    if not other:
        # A stopped stack leaves only `db-heads`: it was used here, by a checkout nothing names.
        return "" if (run / "db-heads").exists() else "this checkout has not used it"
    if Path(other).resolve() == checkout.resolve():
        return ""
    gone = "" if Path(other).is_dir() else ", which is gone"
    return f"it was last used by the checkout at {other}{gone}"


async def exists(url: str) -> bool:
    """Whether the database is there; says so when it is not. `make up` asks before it stops a running stack."""
    dsn, name = _dsn(url)
    try:
        c = await asyncpg.connect(dsn)
    except asyncpg.InvalidCatalogNameError:
        print(f"schema_sync: no database {name}; check OPS_DATABASE_URL. Nothing was stopped.")
        return False
    await c.close()
    return True


async def create(url: str, refused: str = "", make_missing: bool = True) -> None:
    """Make the database when it is missing; one that exists is left alone, or stops the run with `refused`. Only an
    offset stack's own ops_runtime_<offset> on the shared postgres goes through here."""
    dsn, name = _dsn(url)
    if not name or name.startswith(REFUSED):
        raise SystemExit(f"schema_sync: refusing to create {name!r}; its runner owns it")
    own_shared_database(name)
    admin = await asyncpg.connect(dsn.rsplit("/", 1)[0] + "/postgres")
    try:
        if not await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            if make_missing:
                await admin.execute(f'CREATE DATABASE "{name}"')
                print(f"schema_sync: created {name}")
        elif refused:
            raise SystemExit(
                f"schema_sync: database {name} already exists and {refused}. Nothing was migrated. Pick another "
                "OPS_PORT_OFFSET, or ADOPT_DB=1 to use it as it is, or ADOPT_DB=1 RESET=1 to start it empty."
            )
    finally:
        await admin.close()


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    url = sys.argv[1]
    args = sys.argv[2:]
    if "--exists" in args:
        return 0 if asyncio.run(exists(url)) else 1
    if "--create" in args or "--check-owner" in args:
        run = Path(args[args.index("--run-dir") + 1]) if "--run-dir" in args else None
        checkout = Path(args[args.index("--checkout") + 1]) if "--checkout" in args else ROOT
        refused = refusal(run, checkout) if run and "--adopt" not in args else ""
        asyncio.run(create(url, refused, "--create" in args))
        if run and "--create" in args:
            run.mkdir(parents=True, exist_ok=True)
            (run / "db-made").write_text(f"{checkout.resolve()}\n")
        return 0
    if "--reset" in sys.argv[2:]:
        asyncio.run(reset(url, CONFIRMED in sys.argv[2:]))
        return 0
    db = asyncio.run(recorded(url))
    if "--recorded" in sys.argv[2:]:
        # What `stack.sh note-migrations` compares from one migrate to the next.
        print("\n".join(f"{table}={db[table] or '-'}" for _, _, table in CHAINS))
        return 0
    if "--begin" in sys.argv[2:]:
        try:
            asyncio.run(begin(url, db))
        except (OSError, asyncpg.PostgresError) as e:
            # Without the note, `--note` marks every chain it cannot place unverified: a warning, never a false pass.
            print(f"schema_sync: could not note where the migrate began: {e}")
        return 0
    records = asyncio.run(read_records(url))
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
