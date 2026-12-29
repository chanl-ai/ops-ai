"""uc-615, api layer: docs/usecases/tools-service/a-team-admin-sets-its-own.md, stories S1-S4 (steps 1-5).
The Apps stack (docs/usecases/lib/apps_walk.py); the fake's sign-in server knows the client `multi-app`.
No model call."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

from apps_walk import account_path, apps_stack
from several_accounts import code_of
from usecase_harness import check, data, finish

APP = "plugin:test.person"


def team_account(w: Any, account: str) -> dict[str, Any]:
    """The app's team account as its detail answers it."""
    return dict(data(w.kept(w.gw.get(account_path(APP, account), headers=w.who["admin"]))) or {})


# A sign-in returns to the console, so its address is set (step 3).
with apps_stack({"OPS_CONSOLE_URL": "https://console.acme.test"}, ops_ai_apps={"test.person": "multi-zoom"}) as w:
    secret = w.m["clients"]["multi-app"]
    admin, builder = w.who["admin"], w.who["builder"]

    # 1. Turned on with no app of its own, the app signs in with Ops AI's app.
    account = w.turn_on("admin", "test.person", signIn="team")
    first = team_account(w, account)
    check(
        "1 the app turned on with no credential of the team's signs in with Ops AI's app",
        account != "con_missing" and first.get("platformApp") == "test.person",
        first,
    )

    # 2. The team's own client id and secret, made under Credentials, then picked by the account; read back with no
    # secret.
    path = account_path(APP, account)
    own = w.credential("admin", "test.person", "multi-app", secret)
    saved = w.kept(w.gw.patch(path, json={"revision": first.get("revision"), "credentialId": own}, headers=admin))
    read = team_account(w, account)
    check(
        "2 the team's own app credential is saved: Ops AI's app is no longer used, the client is multi-app, and no "
        "answer carries the secret",
        saved.status_code == 200
        and read.get("credentialId") == own
        and not read.get("platformApp")
        and (read.get("settings") or {}).get("clientId") == "multi-app"
        and not any(secret in t for t in w.seen),
        (saved.status_code, saved.text[:200], read),
    )

    # 3. Test with my account: a sign-in through the team's app, finished as every sign-in is.
    test = f"{path}/test-credential"
    started = w.kept(w.gw.post(test, json={}, headers=admin))
    url = str((data(started) or {}).get("authorizeUrl") or "") if started.status_code == 200 else ""
    client = parse_qs(urlsplit(url).query).get("client_id", [""])[0]
    done = w.finish_sign_in("admin", started, "harbor.ops")
    health = (data(done) or {}).get("health") or {}
    check(
        "3 Test with my account signs in through client multi-app and answers ok as harbor.ops",
        client == "multi-app" and health.get("status") == "ok" and health.get("account") == "harbor.ops",
        {"start": started.text[:200], "done": done.text[:200]},
    )

    # 4. Only an admin makes an app credential or picks one for the account; a refused one is not made.
    before = w.kept(w.gw.get("/v1/app-credentials", headers=admin))
    body = {"app": APP, "clientId": "multi-app", "clientSecret": secret}
    not_made = w.kept(w.gw.post("/v1/app-credentials", json=body, headers=builder))
    after = w.kept(w.gw.get("/v1/app-credentials", headers=admin))
    not_picked = w.kept(
        w.gw.patch(
            path,
            json={"revision": team_account(w, account).get("revision"), "credentialId": own},
            headers=builder,
        )
    )
    check(
        "4 the builder is refused making an app credential and picking one for the account (403 role_required each); none "
        "is made",
        [(r.status_code, code_of(r)) for r in (not_made, not_picked)] == [(403, "role_required")] * 2
        and before.status_code == 200
        and own in before.text
        and data(after) == data(before),
        {"make": not_made.text[:200], "pick": not_picked.text[:200], "before": data(before), "after": data(after)},
    )

    # 5. Secrets holds values tools reference; no sign-in shows there.
    made = w.kept(w.gw.post("/v1/secrets", json={"name": "DESK_WEBHOOK", "value": "whk-7d1e40c2"}, headers=admin))
    # Every page of the list, which answers 50 at most.
    names: list[Any] = []
    before = len(w.seen)
    for n in range(1, 100):
        listed = data(w.kept(w.gw.get(f"/v1/secrets?page={n}&pageSize=50", headers=admin))) or {}
        names += [s.get("name") for s in listed.get("data") or []]
        if not (listed.get("pagination") or {}).get("hasNext"):
            break
    check(
        "5 Secrets lists the tool's secret with no value, and nothing for the app's client or a sign-in",
        made.status_code in (200, 201)
        and "DESK_WEBHOOK" in names
        and not any("multi-app" in str(n) or "sign" in str(n).lower() for n in names)
        and not any("whk-7d1e40c2" in t for t in w.seen[before:]),
        {"made": made.text[:200], "names": names},
    )

finish()
