"""uc-954, api layer: docs/usecases/tools-service/turning-an-app-on-again-with.md. Salesforce is turned on as the
team's shared login, then its turn-on is saved again with each person signing in; the account's row and a call acting
for a person who has not signed in show the change applied."""

from __future__ import annotations

from several_accounts import MAYA, SF, retail_on, rig
from usecase_harness import check, finish

with rig("uc-954") as r:
    retail_on(r)
    account = r.ids["retail"]
    check("1 the account signs in as the team", r.row(r.priya, account).get("signIn") == "team", r.row(r.priya, account))
    again = r.gw.put(
        f"/v1/apps/{SF}/team",
        json={"enabled": True, "signIn": "person", "settings": {"login_url": r.sf["login_url"]}},
        headers=r.priya,
    )
    row = r.row(r.priya, account)
    check("2 saving the turn-on again with each person signing in changes the account",
          again.status_code == 200 and row.get("signIn") == "person", {"status": again.status_code, "row": row})  # fmt: skip
    since = r.calls_so_far()
    refused = r.call(accounts={SF: "Retail org"}, acting_for=MAYA)
    why = str((((refused.json().get("data") or {}).get("output") or {}).get("error") or {}).get("code"))
    check("3 a call for a person who has not signed in is refused and reaches no query",
          why == "CONNECTION_NOT_LINKED" and not r.hosts(since), {"code": why, "body": refused.text[:200]})  # fmt: skip
finish()
