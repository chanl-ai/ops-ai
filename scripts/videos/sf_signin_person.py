"""Signs a person in to the team's Salesforce with scripts/sf_signin.py (the JWT bearer flow), for a first sign-in.

    OPS_SIGNIN_TEAM=<team id> python scripts/videos/sf_signin_person.py env --as <email>

sf_signin.py lists only accounts a person has already signed in to, so a first sign-in is refused; this asks for every
account the person may connect, signs in to the team in OPS_SIGNIN_TEAM instead of the person's default team, and
records the org address the way the console's own sign-in does, since the script stores only the token.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sf_signin


def account(ops, app):
    rows = [r for r in ops.raw.tools.apps_my_accounts(every=True) if r.get("app") == app]
    if not rows:
        raise sf_signin.Refused(f"this person's team has no {app} account to sign in to")
    return rows[0]


sf_signin.account = account

_Namespace = argparse.Namespace


def _team_namespace(**kw):
    if kw.get("team", "x") is None and "as_role" in kw:
        kw["team"] = os.environ["OPS_SIGNIN_TEAM"]
    return _Namespace(**kw)


argparse.Namespace = _team_namespace  # type: ignore[misc,assignment]

from datetime import UTC, datetime  # noqa: E402
from urllib.parse import urlsplit  # noqa: E402

from ops_tools.auth.tokens import Tokens  # noqa: E402

_store_answer = Tokens.store_answer


async def store_answer(self, tenant, conn, answer, *args, **kw):
    out = await _store_answer(self, tenant, conn, answer, *args, **kw)
    url = str(answer.get("instance_url") or "").rstrip("/")
    parts = urlsplit(url)
    if parts.scheme != "https" or not (parts.hostname or "").endswith(".my.salesforce.com"):
        raise sf_signin.Refused(f"the token named {parts.hostname or 'no host'} as the org address")
    await self.store.set_plugin_settings(tenant, conn, {"instance_url": url})
    held = await self.store.get(tenant, conn)
    await self.store.change(
        tenant,
        conn,
        held.revision,
        {"settings": {**dict(held.settings or {}), "baseUrl": f"https://{parts.hostname}"}},
        actor="sf-signin",
        at=datetime.now(UTC),
        action="changed",
        detail={"settings": ["baseUrl"]},
    )
    print("org address recorded")
    return out


Tokens.store_answer = store_answer
sys.exit(sf_signin.main())
