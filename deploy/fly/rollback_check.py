"""Whether the image of an older commit may start on the database a URL names:

    OPS_DATABASE_URL=postgresql+asyncpg://... python deploy/fly/rollback_check.py <folder with the commit's files>

Read by stg_deploy.sh before a rollback replaces the machine. The answer is the one each service gives when it starts
(ops_store.schema_version.verdict), asked of every chain in the commit's deploy/images/chains. A chain the database
records and the commit does not have is not asked about: no process of that image reads it. Prints, per chain, what the
database records and what the commit needs. Exit 0 when every chain may start, 1 when one may not, 2 when the commit's
chains or the database cannot be read. The session is read-only and no URL is printed.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import create_async_engine

from ops_store.schema_version import recorded_revisions, verdict

# A proxy can listen and pass nothing on. Each try gets 20 s and ops_store tries three times, so that is refused after
# about a minute.
TIMEOUT_S = 20


def chains(root: Path) -> dict[str, ScriptDirectory]:
    """The commit's own chains, each with every revision file loaded: one that does not load cannot be judged."""
    lines = (line.strip() for line in (root / "deploy/images/chains").read_text().splitlines())
    found = {
        name: ScriptDirectory(str(root / "services" / f"{name}-service" / "migrations"))
        for name in lines
        if name and not name.startswith("#")
    }
    if not found:
        raise ValueError("deploy/images/chains names no chain")
    for name, chain in found.items():
        if not chain.get_heads():
            raise ValueError(f"{name} has no revision")
    return found


async def recorded(url: str) -> list[str]:
    read_only = {"default_transaction_read_only": "on"}
    engine = create_async_engine(
        url, connect_args={"timeout": TIMEOUT_S, "command_timeout": TIMEOUT_S, "server_settings": read_only}
    )
    try:
        return await recorded_revisions(engine)
    finally:
        await engine.dispose()


def main() -> int:
    try:
        wanted = chains(Path(sys.argv[1]))
    except Exception as e:  # a revision file is code and can fail in any way
        print(f"stg-rollback: the commit's migration chains cannot be read: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    try:
        found = asyncio.run(recorded(os.environ["OPS_DATABASE_URL"]))
    except Exception as e:  # refused, timed out, wrong login: only the kind, since a message may carry the address
        print(f"stg-rollback: the database cannot be read ({type(e).__name__})", file=sys.stderr)
        return 2
    ours = {r.revision for chain in wanted.values() for r in chain.walk_revisions()}
    # The records carry no chain's name, so one the commit does not have cannot be put to a chain.
    others = ", ".join(r for r in found if r not in ours)
    none = "none of the commit's revisions" + (f", only {others}" if others else "")
    refused = 0
    for name, chain in wanted.items():
        known = {r.revision for r in chain.walk_revisions()}
        has = ", ".join(r for r in found if r in known) or none
        print(f"stg-rollback: {name}: the database records {has}; the commit needs {', '.join(chain.get_heads())}")
        problem = verdict(chain, found, name)
        if problem:
            print(f"stg-rollback: {problem}", file=sys.stderr)
            refused += 1
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
