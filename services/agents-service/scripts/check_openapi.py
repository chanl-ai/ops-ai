"""The agents service's OpenAPI document is complete and committed; the gate itself is `ops_service_kit.openapi`.
Beside it, failure-codes.json lists the codes that have words (`error_words.WORDS`), for tools-service's test
that every code it raises is listed.

uv run python scripts/check_openapi.py          # check
uv run python scripts/check_openapi.py --write  # regenerate both files after a route change or a new code
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from ops_agents.api.app import create_app
from ops_agents.api.error_words import WORDS
from ops_service_kit import openapi
from ops_service_kit.settings import Settings, isolate_from_stack

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = ROOT / "openapi.json"
FAILURE_CODES = ROOT / "failure-codes.json"
ALLOWLIST = ROOT / "openapi-untyped.txt"
REPO_ALLOWLIST = "services/agents-service/openapi-untyped.txt"


# The app is built to read its routes: the fixed dev user, and none of a running stack's addresses.
isolate_from_stack()


def document() -> dict[str, Any]:
    app = create_app(Settings(database_url="sqlite+aiosqlite://", seed_dir=ROOT / "tests" / "fixtures" / "seed"))
    return app.openapi()


def failure_codes() -> str:
    return json.dumps(sorted(WORDS), indent=2) + "\n"


def code_problems() -> list[str]:
    held = FAILURE_CODES.read_text() if FAILURE_CODES.exists() else None
    if held == failure_codes():
        return []
    return [f"{FAILURE_CODES.name} differs from the codes of error_words.WORDS; run this script with --write"]


def problems(doc: dict[str, Any]) -> list[str]:
    found = openapi.problems(
        doc,
        allowlist_path=ALLOWLIST,
        document_path=DOCUMENT,
        committed=openapi.committed_count(REPO_ALLOWLIST, ROOT),
    )
    return [*found, *code_problems()]


def main() -> int:
    write = "--write" in sys.argv
    if write:
        FAILURE_CODES.write_text(failure_codes())
    code, lines = openapi.report(
        document(),
        allowlist_path=ALLOWLIST,
        document_path=DOCUMENT,
        committed=openapi.committed_count(REPO_ALLOWLIST, ROOT),
        write=write,
    )
    drifted = code_problems()
    print("\n".join([*lines, *drifted]))
    return 1 if drifted else code


if __name__ == "__main__":
    raise SystemExit(main())
