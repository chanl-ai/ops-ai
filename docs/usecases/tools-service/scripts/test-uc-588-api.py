"""uc-588, api layer: docs/usecases/tools-service/plugin-sign-in-methods.md, stories S1 to S5, S8, S10 and S11.

platform-service signs the seeded people in; tools-service runs with plugins on and loads one test plugin per sign-in
method from services/tools-service/tests/plugin_kinds (OPS_PLUGIN_PATHS); the fake system
(docs/usecases/lib/fake_multi_auth.py) accepts each method's credential only, issues OAuth tokens through
mock-oauth2-server, and serves a listener that demands a client certificate. No model call."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
from apps_walk import account_path, apps_stack
from fake_multi_auth import CLIENTS, PERSON_KEYS, SECRETS, digest
from usecase_harness import LOG_DIR, TOOLS_PORT, check, data, every_page, finish

STATIC = {
    "test.open": ("open", {}),
    "test.header-key": ("header_key", {"key": SECRETS["key"]}),
    "test.query-key": ("query_key", {"key": SECRETS["key"]}),
    "test.basic": ("basic", {"username": SECRETS["username"], "password": SECRETS["password"]}),
    "test.bearer": ("bearer", {"token": SECRETS["token"]}),
}
WRONG = "wrong-secret-0000"
PERSON, PERSON_KEY = "plugin:test.person", "plugin:test.person-key"


def output(r: httpx.Response) -> dict[str, Any]:
    return dict((data(r) or {}).get("output") or {}) if r.status_code == 200 else {}


def error(r: httpx.Response) -> dict[str, Any]:
    try:
        body = r.json()
    except ValueError:
        return {}
    found = (body.get("data") or {}).get("output", {}).get("error") if body.get("data") else body.get("error")
    return dict(found or {})


def last(fake: Any, method: str) -> dict[str, Any]:
    return next((c for c in reversed(fake.state()["calls"]) if c["method"] == method), {})


with apps_stack({"OPS_CONSOLE_URL": "https://console.acme.test"}) as w:
    m, gw, fake = w.m, w.gw, w.m["fake"]
    priya, james, ravi = w.who["admin"], w.who["builder"], w.who["viewer"]

    # 1. Every test plugin loads; Security lists the system's hosts.
    loaded = every_page(gw, "/v1/apps", headers=priya)
    ids = sorted(str(c["pluginId"]) for c in loaded if c.get("kind") == "plugin")
    listed_hosts = data(w.kept(gw.get("/v1/egress", headers=w.who["security"]))) or {}
    check(
        "1 all nine test plugins load, and Security lists the system's hosts",
        len([i for i in ids if i.startswith("test.")]) == 9
        and set(m["hosts"]) <= {h.get("host") for h in listed_hosts.get("hosts") or []}
        and m["range"] in [r.get("cidr") for r in listed_hosts.get("ranges") or []],
        {"ids": ids, "listed": listed_hosts},
    )

    # 2-6. Each method a team gives once: turned on, Test connection passes, and a run's call reaches the system
    # signed in the way the plugin said.
    for n, (plugin, (short, credentials)) in enumerate(STATIC.items(), start=2):
        account = w.turn_on("admin", plugin, credentials=credentials)
        tested = w.test("admin", f"plugin:{plugin}", account)
        method = plugin.removeprefix("test.")
        called = w.call(f"{short}_get_record", args={"id": "rec-1042"})
        seen = last(fake, method)
        secret = next(iter(v for k, v in credentials.items() if k != "username"), None)
        check(
            f"{n} {method}: turned on with its credential, Test connection passes, and the call reaches the system "
            "signed in where the plugin said",
            account != "con_missing" and tested.get("status") == "ok"
            and output(called).get("record", {}).get("id") == "rec-1042"
            and seen.get("accepted") is True and seen.get("credential") == (digest(secret) if secret else None),
            {"account": account, "health": tested, "call": called.text[:300], "seen": seen},
        )  # fmt: skip

    # 7. OAuth client credentials: the token comes from the plugin's token address; after it expires, a new one.
    cc_app = w.credential("admin", "test.client", "multi-cc", CLIENTS["multi-cc"])
    cc_id = w.turn_on("admin", "test.client", credentialId=cc_app)
    cc_health = w.test("admin", "plugin:test.client", cc_id)
    first = w.call("client_get_record", args={"id": "rec-1042"})
    fake.expire()
    renewed = w.call("client_get_record", args={"id": "rec-1042"})
    grants = [r["grant"] for r in fake.state()["token_requests"] if r["client"] == "multi-cc" and r["accepted"]]
    check(
        "7 a client-credentials plugin fetches its token, and after the token expires the next call gets a new one",
        cc_id != "con_missing" and cc_health.get("status") == "ok"
        and output(first).get("as") == "client" and output(renewed).get("as") == "client"
        and grants.count("client_credentials") >= 2,
        {"account": cc_id, "health": cc_health, "renewed": renewed.text[:300], "grants": grants},
    )  # fmt: skip

    # 8. Each person signs in with their own account; Test connection as each reaches the system as that person; a
    # call with nobody behind it gets no one's account.
    person_app = w.credential("admin", "test.person", "multi-app", CLIENTS["multi-app"])
    person_id = w.turn_on("admin", "test.person", signIn="person", credentialId=person_app)
    signed = [
        w.sign_in("builder", PERSON, person_id, "james.person"),
        w.sign_in("approver", PERSON, person_id, "maya.person"),
    ]
    as_james = w.test("builder", PERSON, person_id)
    james_seen = last(fake, "person").get("as")
    as_maya = w.test("approver", PERSON, person_id)
    maya_seen = last(fake, "person").get("as")
    nobody = w.call("person_get_record", args={"id": "rec-1042"})
    check(
        "8 two people sign in with their own accounts, each one's test reaches the system as them, and a call with "
        "nobody behind it is refused with CONNECTION_NOT_LINKED",
        person_id != "con_missing" and signed == [200, 200]
        and as_james.get("status") == "ok" and james_seen == "james.person"
        and as_maya.get("status") == "ok" and maya_seen == "maya.person"
        and error(nobody).get("code") == "CONNECTION_NOT_LINKED",
        {"account": person_id, "signed": signed, "james": (as_james, james_seen),
         "maya": (as_maya, maya_seen), "nobody": nobody.text[:300]},
    )  # fmt: skip

    # 9. A person's token is renewed with its refresh token once it expires.
    fake.expire()
    again = w.test("builder", PERSON, person_id)
    refreshed = [r for r in fake.state()["token_requests"] if r["grant"] == "refresh_token" and r["accepted"]]
    check(
        "9 after James's token expires, his next use renews it with the refresh token and still acts as James",
        again.get("status") == "ok" and last(fake, "person").get("as") == "james.person" and len(refreshed) >= 1,
        {"health": again, "refreshes": len(refreshed)},
    )

    # 10. A client certificate given beside the sign-in is presented on Test connection and the call.
    cert = {"clientCertificate": m["client_cert"], "clientKey": m["client_key"], "trustedCa": m["mtls_ca"]}
    cert_id = w.turn_on("admin", "test.cert", settings={"base_url": m["mtls_base"]}, credentials=cert)
    cert_health = w.test("admin", "plugin:test.cert", cert_id)
    cert_call = w.call("cert_get_record", args={"id": "rec-1042"})
    check(
        "10 a team gives a client certificate, its key and the system's CA; Test connection and the call pass",
        cert_id != "con_missing" and cert_health.get("status") == "ok"
        and output(cert_call).get("as") == "certificate",
        {"account": cert_id, "health": cert_health, "call": cert_call.text[:300]},
    )  # fmt: skip

    # 11. Wrong secrets, in a second team: a wrong key fails Test connection naming the 401 and the call with
    # UPSTREAM_ERROR 401; a wrong client secret fails at the token fetch and the connection needs reconnecting; no
    # certificate fails as a TLS handshake failure.
    bad_key_id = w.turn_on("platform", "test.header-key", credentials={"key": WRONG})
    bad_key_health = w.test("platform", "plugin:test.header-key", bad_key_id)
    bad_key_call = w.call("header_key_get_record", team="team_platform", args={"id": "rec-1042"})
    bad_cc_app = w.credential("platform", "test.client", "multi-cc", WRONG)
    bad_cc_id = w.turn_on("platform", "test.client", credentialId=bad_cc_app)
    bad_cc_call = w.call("client_get_record", team="team_platform", args={"id": "rec-1042"})
    bad_cc_page = w.kept(gw.get(account_path("plugin:test.client", bad_cc_id), headers=w.who["platform"]))
    bad_cc_status = (data(bad_cc_page) or {}).get("status")
    only_ca = {"trustedCa": m["mtls_ca"]}
    no_cert_id = w.turn_on("platform", "test.cert", settings={"base_url": m["mtls_base"]}, credentials=only_ca)
    no_cert_health = w.test("platform", "plugin:test.cert", no_cert_id)
    no_cert_call = w.call("cert_get_record", team="team_platform", args={"id": "rec-1042"})
    check(
        "11 a wrong key fails with the system's 401, a wrong client secret with AUTH_FAILED and needs_reconnect, and "
        "a missing certificate with TLS_FAILED, on Test connection and the call",
        bad_key_health.get("status") == "failed" and "401" in str(bad_key_health.get("message"))
        and error(bad_key_call).get("code") == "UPSTREAM_ERROR" and error(bad_key_call).get("status") == 401
        and error(bad_cc_call).get("code") == "AUTH_FAILED" and bad_cc_status == "needs_reconnect"
        and no_cert_health.get("code") == "TLS_FAILED" and error(no_cert_call).get("code") == "TLS_FAILED",
        {"key": (bad_key_health, error(bad_key_call)), "cc": (error(bad_cc_call), bad_cc_status),
         "cert": (no_cert_health, error(no_cert_call))},
    )  # fmt: skip

    # 12. A Python tool that returns what the system says it was sent never carries the token.
    echoed = w.call("bearer_echo")
    check(
        "12 a plugin's Python tool that echoes the request it sent returns no credential",
        echoed.status_code == 200 and bool(output(echoed)) and SECRETS["token"] not in echoed.text,
        echoed.text[:300],
    )

    # 20. Each person connects the API-key desk with their own key: Test connection as each reaches the
    # system as them; a call with nobody behind it uses nobody's key; Your connections lists it by method, no key.
    def give(role: str, conn: str, key: str) -> httpx.Response:
        body = {"credentials": {"key": key}}
        return w.kept(gw.put(f"/v1/me/accounts/{conn}/credentials", json=body, headers=w.who[role]))

    keyed_id = w.turn_on("admin", "test.person-key", signIn="person")
    offered = data(w.kept(gw.get("/v1/me/accounts", params={"every": "true"}, headers=james))) or []
    gave = [
        give("builder", keyed_id, PERSON_KEYS["james"]).status_code,
        give("approver", keyed_id, PERSON_KEYS["maya"]).status_code,
    ]
    key_james = w.test("builder", PERSON_KEY, keyed_id)
    james_key_seen = last(fake, "person-key").get("as")
    key_maya = w.test("approver", PERSON_KEY, keyed_id)
    maya_key_seen = last(fake, "person-key").get("as")
    nobody_key = w.call("person_key_get_record", args={"id": "rec-1042"})
    listed = data(w.kept(gw.get("/v1/me/accounts", headers=james))) or []
    check(
        "20 two people connect an API-key app with their own keys: each one's test reaches the system as them, a call "
        "with nobody behind it is refused, and Your connections names the method and never the key",
        keyed_id != "con_missing" and gave == [200, 200]
        and any(r["connectionId"] == keyed_id and not r["connected"] and r["personFields"] == ["key"] for r in offered)
        and key_james.get("status") == "ok" and james_key_seen == "james"
        and key_maya.get("status") == "ok" and maya_key_seen == "maya"
        and error(nobody_key).get("code") == "CONNECTION_NOT_LINKED"
        and any(r["connectionId"] == keyed_id and r["method"] == "API key" for r in listed),
        {"account": keyed_id, "gave": gave, "james": (key_james, james_key_seen),
         "maya": (key_maya, maya_key_seen), "nobody": nobody_key.text[:300], "listed": listed},
    )  # fmt: skip

    # 21. A wrong key fails for its person alone; Disconnect removes it, so their next test asks them to connect.
    give("builder", keyed_id, WRONG)
    wrong = w.test("builder", PERSON_KEY, keyed_id)
    still = w.test("approver", PERSON_KEY, keyed_id)
    status = (data(w.kept(gw.get(account_path(PERSON_KEY, keyed_id), headers=priya))) or {}).get("status")
    gone = w.kept(gw.delete(f"/v1/me/accounts/{keyed_id}", headers=james))
    after = w.test("builder", PERSON_KEY, keyed_id)
    check(
        "21 a wrong key fails James's test with the system's 401 while Maya's passes and the connection stays healthy; "
        "after Disconnect his test asks him to connect",
        wrong.get("status") != "ok" and "401" in json.dumps(wrong)
        and still.get("status") == "ok" and status == "healthy"
        and gone.status_code == 204 and after.get("code") == "CONNECTION_NOT_LINKED",
        {"wrong": wrong, "maya": still, "status": status, "gone": gone.status_code, "after": after},
    )  # fmt: skip

    # 23. A key the system refuses is marked on its person's row: Your connections says refused and why, the
    # next use asks for a new key without sending the refused one again, and a new key clears it.
    give("builder", keyed_id, WRONG)
    refused_test = w.test("builder", PERSON_KEY, keyed_id)
    marked = [
        r
        for r in data(w.kept(gw.get("/v1/me/accounts", params={"every": "true"}, headers=james))) or []
        if r["connectionId"] == keyed_id
    ]
    sent_before = len([c for c in fake.state()["calls"] if c["method"] == "person-key"])
    asked_again = w.test("builder", PERSON_KEY, keyed_id)
    sent_after = len([c for c in fake.state()["calls"] if c["method"] == "person-key"])
    give("builder", keyed_id, PERSON_KEYS["james"])
    renewed_key = w.test("builder", PERSON_KEY, keyed_id)
    cleared = [
        r
        for r in data(w.kept(gw.get("/v1/me/accounts", params={"every": "true"}, headers=james))) or []
        if r["connectionId"] == keyed_id
    ]
    check(
        "23 a refused key shows as refused with the system's 401 in Your connections, the next test asks for a new key "
        "without sending the old one, and a new key clears it",
        "401" in json.dumps(refused_test)
        and [(r["refused"], "401" in (r["refusedReason"] or "")) for r in marked] == [(True, True)]
        and asked_again.get("code") == "CONNECTION_NOT_LINKED" and sent_after == sent_before
        and renewed_key.get("status") == "ok" and [r["refused"] for r in cleared] == [False],
        {"refused": refused_test, "marked": marked, "again": asked_again, "sent": (sent_before, sent_after),
         "renewed": renewed_key, "cleared": cleared},
    )  # fmt: skip

    # 30-31 (group C): My accounts, from the app page and from a chat card's connect link.
    # 30. Ravi (viewer) connects his own account from the app page; My accounts lists it as connected as him.
    signed_ravi = w.sign_in("viewer", PERSON, person_id, "ravi.person")
    mine = [r for r in data(w.kept(gw.get("/v1/me/accounts", headers=ravi))) or [] if r["connectionId"] == person_id]
    check(
        "30 Ravi (viewer) connects his own account from the app page, and My accounts reads connected as ravi.person",
        signed_ravi == 200 and [(r["connected"], r.get("account")) for r in mine] == [(True, "ravi.person")],
        {"signed": signed_ravi, "mine": mine},
    )

    # 31. A run Priya started needs her account: the refusal carries a connect link, she opens it and signs in, and
    # the run's next call reads as her.
    needed = w.call("person_get_record", args={"id": "rec-1042"}, acting_for="p.shah@harborpine.example")
    found = re.search(r"link=([\w-]+)", needed.text)
    link = found.group(1) if found else ""
    opened = w.kept(gw.post("/v1/connect-links/sign-in", json={"link": link}, headers=priya))
    w.finish_sign_in("admin", opened, "priya.person")
    again = w.call("person_get_record", args={"id": "rec-1042"}, acting_for="p.shah@harborpine.example")
    check(
        "31 a run Priya started asks for her account with a connect link; after she signs in from it the run reads as "
        "priya.person",
        error(needed).get("code") == "CONNECTION_NOT_LINKED"
        and bool(link)
        and opened.status_code == 200
        and output(again).get("as") == "priya.person",
        {"needed": needed.text[:200], "opened": opened.text[:200], "again": again.text[:200]},
    )

    # 13. No answer read above, no call log row and no service log line carries any secret given.
    for who in (priya, w.who["platform"]):
        w.seen.append(json.dumps(every_page(gw, "/v1/apps", headers=who)))
        w.seen.append(gw.get("/v1/executions", headers=who).text)
    logs = "".join(p.read_text(errors="replace") for p in LOG_DIR.glob(f"tools-{TOOLS_PORT}.log"))
    secrets = [*SECRETS.values(), *CLIENTS.values(), *PERSON_KEYS.values(), WRONG, m["client_key"].split("\n")[1]]
    leaked = [digest(s) for s in secrets if s != SECRETS["username"] and any(s in t for t in [*w.seen, logs])]
    check(
        "13 no API answer, call log row or tools-service log line shows a key, password, token, client secret or "
        "private key",
        not leaked and len(w.seen) > 20 and bool(logs),
        {"leaked (digests)": leaked, "answers read": len(w.seen)},
    )

finish()
