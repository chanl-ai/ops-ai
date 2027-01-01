"""What a team does to connect the fake apps, over tools-service's own routes: Security allows the fakes' names and
private range; a team admin adds the team's Microsoft app (its client id and secret), turns SharePoint on with it and
signs the team in through the fake Microsoft sign-in; Zendesk is turned on with the team's OAuth client and signed in
on the fake's own page; and Confluence is turned on with an account's email and API token and tested. Each function
answers the steps' statuses and the account's id, never a credential, state or code.

`python -m fake_apps.setup` does the first two on the running stack and prints the Confluence address, email and
token, so a person can do that sign-in in the console; with an action it changes an app instead (`make fake-apps`)."""

from __future__ import annotations

import argparse
import importlib
import os
import sys
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import httpx

from .systems import ACTIONS, APPS, browser_sign_in

SHAREPOINT_APP = "plugin:opsai.sharepoint"
CONFLUENCE_APP = "plugin:opsai.confluence"
ZENDESK_APP = "plugin:opsai.zendesk"
NOTE = "fake SharePoint, Confluence and Zendesk"
Headers = dict[str, str]


def _data(res: httpx.Response) -> dict[str, Any]:
    """The answer's `data` object; empty when the answer holds none."""
    try:
        found: Any = res.json().get("data")
    except (ValueError, AttributeError):
        return {}
    return cast(dict[str, Any], found) if isinstance(found, dict) else {}


def _through_the_page(info: dict[str, Any], authorize_url: str) -> dict[str, str]:
    ca_file = info["settings"]["OPS_EGRESS_CA_FILE"]
    return browser_sign_in(info["address"], info["port"], authorize_url, ca_file)


def allow(gw: httpx.Client, info: dict[str, Any], security: Headers) -> list[int]:
    """Security lists each of the fakes' names and their private range; the status of each request."""
    done = [gw.post("/v1/egress/hosts", json={"value": h, "note": NOTE}, headers=security) for h in info["hosts"]]
    done.append(gw.post("/v1/egress/ranges", json={"value": info["range"], "note": NOTE}, headers=security))
    return [r.status_code for r in done]


def sharepoint(gw: httpx.Client, info: dict[str, Any], admin: Headers) -> dict[str, Any]:
    """The team's Microsoft app, SharePoint turned on with it, and the team signed in through the fake sign-in page,
    which a person's own browser cannot reach: it would open Microsoft's."""
    app = info["sharepoint"]
    made = gw.post(
        "/v1/app-credentials",
        json={
            "app": SHAREPOINT_APP,
            "name": "Contoso Entra app",
            "clientId": app["clientId"],
            "clientSecret": app["clientSecret"],
        },
        headers=admin,
    )
    credential = str(_data(made).get("id") or "cred_missing")
    on = gw.put(f"/v1/apps/{SHAREPOINT_APP}/team", json={"enabled": True, "credentialId": credential}, headers=admin)
    account = str(_data(on).get("connectionId") or "con_missing")
    started = gw.post(f"/v1/apps/{SHAREPOINT_APP}/accounts/{account}/sign-in", json={"account": "team"}, headers=admin)
    opened = urlsplit(str(_data(started).get("authorizeUrl") or ""))
    back = _through_the_page(info, opened.geturl()) if started.status_code == 200 else {}
    done = gw.post(
        "/v1/sign-ins/complete", json={"state": back.get("state", ""), "code": back.get("code", "")}, headers=admin
    )
    return {
        "credential": made.status_code,
        "on": on.status_code,
        "account": account,
        "opened": f"{opened.hostname}{opened.path}",
        "done": done.status_code,
        **({} if done.status_code == 200 else {"said": done.text[:300]}),
    }


def zendesk(gw: httpx.Client, info: dict[str, Any], admin: Headers) -> dict[str, Any]:
    """The team's Zendesk OAuth client with the account's address, Zendesk turned on with it, and the team signed in
    through the fake's own sign-in page, which answers on the fakes' address only."""
    app = info["zendesk"]
    made = gw.post(
        "/v1/app-credentials",
        json={
            "app": ZENDESK_APP,
            "name": "Acme Zendesk client",
            "clientId": app["clientId"],
            "clientSecret": app["clientSecret"],
            "settings": {"site_url": app["siteUrl"]},
        },
        headers=admin,
    )
    credential = str(_data(made).get("id") or "cred_missing")
    on = gw.put(f"/v1/apps/{ZENDESK_APP}/team", json={"enabled": True, "credentialId": credential}, headers=admin)
    account = str(_data(on).get("connectionId") or "con_missing")
    started = gw.post(f"/v1/apps/{ZENDESK_APP}/accounts/{account}/sign-in", json={"account": "team"}, headers=admin)
    opened = urlsplit(str(_data(started).get("authorizeUrl") or ""))
    back = _through_the_page(info, opened.geturl()) if started.status_code == 200 else {}
    done = gw.post(
        "/v1/sign-ins/complete", json={"state": back.get("state", ""), "code": back.get("code", "")}, headers=admin
    )
    return {
        "credential": made.status_code,
        "on": on.status_code,
        "account": account,
        "opened": f"{opened.hostname}{opened.path}",
        "done": done.status_code,
        **({} if done.status_code == 200 else {"said": (made.text if made.status_code >= 400 else done.text)[:300]}),
    }


def confluence(gw: httpx.Client, info: dict[str, Any], admin: Headers) -> dict[str, Any]:
    """Confluence turned on with the fake's address, email and API token, as the form in Apps does, and tested."""
    site = info["confluence"]
    on = gw.put(
        f"/v1/apps/{CONFLUENCE_APP}/team",
        json={
            "enabled": True,
            "kind": "basic",
            "settings": {"site_url": site["siteUrl"]},
            "credentials": {"username": site["email"], "password": site["token"]},
        },
        headers=admin,
    )
    account = str(_data(on).get("connectionId") or "con_missing")
    tested = gw.post(f"/v1/apps/{CONFLUENCE_APP}/accounts/{account}/test", json={"account": "team"}, headers=admin)
    health: Any = _data(tested).get("health") if tested.status_code == 200 else tested.text[:300]
    return {"on": on.status_code, "account": account, "health": health}


def _control_url() -> str:
    return f"http://127.0.0.1:{os.environ.get('OPS_FAKE_APPS_CONTROL_PORT', '8748')}"


def _stack_headers(who: str) -> tuple[str, Headers]:
    """tools-service's address on the stack and the headers of a seeded person signed in there (scripts/api_as.py)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "scripts"))
    api_as: Any = importlib.import_module("api_as")
    urls: dict[str, str] = api_as.addresses("local")
    session: dict[str, Any] = api_as.token("local", who, urls, fresh=True)
    team = session.get("team")
    return urls["tools"], {"Authorization": f"Bearer {session['token']}", **({"X-Team-Id": str(team)} if team else {})}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="make fake-apps")
    ap.add_argument("--app", choices=APPS)
    ap.add_argument("--do", choices=ACTIONS)
    ap.add_argument("--page")
    ap.add_argument("--security", default="security", help="who allows the addresses: a dev role or a seeded person")
    ap.add_argument("--admin", default="admin", help="who signs the team in: a dev role or a seeded person")
    ns = ap.parse_args(argv)
    with httpx.Client(base_url=_control_url(), timeout=30) as control:
        try:
            info = control.get("/info").raise_for_status().json()
        except httpx.HTTPError:
            sys.stderr.write(
                "make fake-apps: the fake apps are not running; make up starts them (OPS_FAKEAPPS=off does not)\n"
            )
            return 1
        if ns.do:
            if not ns.app and ns.do != "reset":
                sys.stderr.write("make fake-apps: name the app, e.g. APP=confluence DO=edit\n")
                return 2
            said = control.post("/control", json={"app": ns.app or APPS[0], "do": ns.do, "page": ns.page})
            sys.stdout.write(f"{said.json().get('said') or said.json().get('error')}\n")
            return 0 if said.status_code == 200 else 2
    tools, security = _stack_headers(ns.security)
    _, admin = _stack_headers(ns.admin)
    with httpx.Client(base_url=tools, timeout=60) as gw:
        allowed = allow(gw, info, security)
        signed = sharepoint(gw, info, admin)
        helped = zendesk(gw, info, admin)
    ok = all(s in (200, 201, 409) for s in allowed) and signed["done"] == 200 and helped["done"] == 200
    site = info["confluence"]
    lines = [
        f"addresses allowed: {'yes' if all(s in (200, 201, 409) for s in allowed) else allowed}",
        f"SharePoint: {'signed in for the team' if signed['done'] == 200 else signed}",
        f"Zendesk: {'signed in for the team' if helped['done'] == 200 else helped}",
        "Confluence is left for you: in Apps, turn Confluence on and enter",
        f"  address  {site['siteUrl']}",
        f"  email    {site['email']}",
        f"  token    {site['token']}",
        f"Change an app with: make fake-apps APP=confluence DO=edit (DO is one of {', '.join(ACTIONS)})",
    ]
    sys.stdout.write("\n".join(lines) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
