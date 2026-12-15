"""Gives each seeded mailbox the secrets it signs in with, so mail to it starts its workflow on a fresh stack.

The mailboxes in services/agents-service/seed/mailboxes.json name their password in `passwordSecret` and `senderSecret`.
A fresh database has no such secret, and tools-service refuses every read of a mailbox whose secret is missing.
`make up` runs this after the egress step and before the worker starts: it signs in as the Security team's admin and
creates, through tools-service's own secrets API, each secret a seeded mailbox names that its team does not have.
A secret that exists is left as it is (its value may be one a person set). Dev stacks only.
Run alone: `uv run python scripts/dev_mailbox_secrets.py`.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import httpx
from dev_egress import TOOLS, headers  # pyright: ignore[reportMissingImports]

SEED = Path(__file__).resolve().parents[1] / "services" / "agents-service" / "seed" / "mailboxes.json"
# GreenMail, the dev mail server, accepts any password for a mailbox; the value is for the secret to exist.
DEV_PASSWORD = "dev-imap-password"


def missing_secrets(mailboxes: list[dict[str, Any]], existing: dict[str, set[str]]) -> list[tuple[str, str]]:
    """`(team, secret name)` for each secret the mailboxes name that their team does not have, once each."""
    wanted = {
        (str(m["teamId"]), str(m[key])) for m in mailboxes for key in ("passwordSecret", "senderSecret") if m.get(key)
    }
    return sorted(w for w in wanted if w[1] not in existing.get(w[0], set()))


MAX_PAGES = 100


def secret_names(fetch: Callable[[int], dict[str, Any]]) -> set[str]:
    """Every secret name of a team, from every page of the list (`fetch(page)` is one page's `data`)."""
    names: set[str] = set()
    for page in range(1, MAX_PAGES + 1):
        body = fetch(page)
        rows = body["data"]
        names |= {str(s["name"]) for s in rows}
        total_pages = body.get("totalPages")
        if not rows or (total_pages is not None and page >= int(total_pages)):
            break
    return names


def _page(team: str, headers: dict[str, str], page: int) -> dict[str, Any]:
    listed = httpx.get(
        f"{TOOLS}/v1/secrets", params={"teamId": team, "page": page, "pageSize": 100}, headers=headers, timeout=10
    )
    if listed.status_code != 200:
        raise RuntimeError(f"cannot read {team}'s secrets ({listed.status_code}): {listed.text[:200]}")
    return dict(listed.json()["data"])


def main() -> int:
    mailboxes = json.loads(SEED.read_text())
    h = headers()
    existing: dict[str, set[str]] = {}
    for team in sorted({str(m["teamId"]) for m in mailboxes}):
        try:
            existing[team] = secret_names(partial(_page, team, h))
        except RuntimeError as e:
            print(f"dev mailbox secrets: {e}")
            return 1
    wanted = missing_secrets(mailboxes, existing)
    # Lines give counts and status codes only: CodeQL takes the `(team, name)` pair read from a field named
    # `passwordSecret` for a secret, so printing either half of it fails the pull request.
    for added, (team, name) in enumerate(wanted):
        made = httpx.post(
            f"{TOOLS}/v1/secrets", json={"name": name, "value": DEV_PASSWORD, "teamId": team}, headers=h, timeout=10
        )
        if made.status_code not in (200, 201):
            print(f"dev mailbox secrets: added {added} of {len(wanted)}, then HTTP {made.status_code}")
            return 1
    if wanted:
        print(f"dev mailbox secrets: added {len(wanted)} mailbox secrets")
    else:
        print("dev mailbox secrets: every seeded mailbox's secret is there")
    return 0


if __name__ == "__main__":
    sys.exit(main())
