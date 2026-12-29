"""Call any Ops AI API as a dev user or any person: `make api GET /v1/me AS=viewer`, `AS=james`, `AS=<email>`.

AS= is a role in services/platform-service/seed/dev-roles.json, a seeded person's name, first name or email name
from people.json, or an email (local only); the call acts in the team the sign-in names as the person's default
(TEAM= overrides). The person signs in through the real password sign-in, POST /v1/auth/sign-in, with the dev demo
password from Settings (local); on staging (ENV=staging) admin is the first admin from the staging admin file and
team-admin, builder, approver, viewer and chat_user are the role accounts in staging-roles.env. The session is kept in
.run/api-tokens/<env>-<role or email>.json (mode 600) until it expires; a 401 drops it and signs in once more. No
password is printed or cached.

    uv run python scripts/api_as.py api GET /v1/me --as viewer [--env staging] [--team t] [--service tools]
    uv run python scripts/api_as.py sdk "ops.raw.platform.me_get()" --as builder
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from route_name import route

from ops_service_kit.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
# The roles file's roster lines and the roster file have one owner, the staging seed.
sys.path.insert(0, str(ROOT / "deploy" / "fly"))
import role_accounts  # noqa: E402

SEED = ROOT / "services" / "platform-service" / "seed"
# OPS_API_TOKENS moves the cache, so a use case keeps its tokens apart from the developer's.
CACHE = Path(os.environ.get("OPS_API_TOKENS") or ROOT / ".run" / "api-tokens")
# Port settings as scripts/stack.sh reads them, with its defaults.
PORTS = {
    "platform": ("OPS_PLATFORM_PORT", 8710),
    "agents": ("OPS_AGENTS_PORT", 8700),
    "tools": ("OPS_TOOLS_PORT", 8720),
    "kb": ("OPS_KB_PORT", 8740),
    "files": ("OPS_FILES_PORT", 8750),
    "documents": ("OPS_DOCUMENTS_PORT", 8760),
    "models": ("OPS_MODELS_PORT", 8730),
}


class Refused(SystemExit):
    """A setup problem the developer fixes: printed as one line, exit 2."""

    def __init__(self, message: str) -> None:
        super().__init__(2)
        self.message = message


def roles() -> dict[str, str]:
    return {k: v for k, v in json.loads((SEED / "dev-roles.json").read_text()).items() if not k.startswith("_")}


def roster() -> dict[str, Any]:
    return json.loads(role_accounts.roster_file().read_text())


def people() -> list[dict[str, Any]]:
    return roster()["people"]


def is_role(who: str) -> bool:
    """An old role name: dev-roles.json's, or a staging role account's (team-admin, chat_user)."""
    return who in roles() or who in {"team-admin", "chat_user"}


def person_for(who: str) -> dict[str, Any]:
    """The one roster person `who` names: `<org>/<role>` (the holder of the role in the organisation's home team, its
    first team), or a full name, first name, email name or email. An email nobody holds stands for itself (local
    only: staging has no account for it). None found, or two, is refused with one line."""
    data = roster()
    if "/" in who:
        key, _, role = who.partition("/")
        orgs = {str(o["key"]): o for o in data.get("organisations") or []}
        org = orgs.get(key.strip().lower())
        if org is None:
            raise Refused(f"api: AS={who} names no organisation; use one of {', '.join(orgs)}")
        home = org["teams"][0]
        hits = [p for p in data["people"] if p["teams"].get(home) == role]
        if not hits:
            held = sorted({str(p["teams"][home]) for p in data["people"] if home in p["teams"]})
            raise Refused(
                f"api: AS={who}: nobody holds {role} in {org['name']}'s home team; use one of {', '.join(held)}"
            )
    else:
        wanted = who.strip().lower()
        hits = [
            p
            for p in data["people"]
            if wanted
            in (p["email"].lower(), p["name"].lower(), p["name"].split()[0].lower(), p["email"].split("@")[0].lower())
        ]
        if not hits and "@" in who:
            return {"email": who}
        if not hits:
            names = ", ".join(f"{p['name'].split()[0].lower()} ({p['email']})" for p in data["people"])
            raise Refused(
                f"api: AS={who} is not a dev role or a seeded person; use a role ({', '.join(roles())}), "
                f"<org>/<role> ({', '.join(str(o['key']) for o in data.get('organisations') or [])}), an email, "
                f"or one of {names}"
            )
    if len(hits) > 1:
        raise Refused(f"api: AS={who} names {len(hits)} people; use the email: {', '.join(p['email'] for p in hits)}")
    return hits[0]


def email_for(who: str) -> str:
    """The email `who` names: a dev role's, or the roster person's (person_for)."""
    return roles()[who] if who in roles() else str(person_for(who)["email"])


def cache_name(env: str, who: str) -> str:
    """The session file's name: the role as before, else the email with anything but [a-z0-9._-] dropped."""
    # A role names its account (on staging, a line in staging-roles.env), so it keeps its own file.
    key = who if is_role(who) else email_for(who)
    return f"{env}-{re.sub(r'[^a-z0-9._-]', '_', key.lower())}.json"


def team_of(principal: dict[str, Any]) -> str | None:
    """The team a call acts in when none is named: the sign-in's own default team, else its first."""
    return principal.get("teamId") or next(iter(principal.get("teamIds") or []), None)


def home_team(who: str) -> tuple[str, str] | None:
    """The team a roster person acts in when no TEAM= is given, as (local id, staging name): the organisation's home
    team for `<org>/<role>`, else the person's first team. The sign-in names a default team only for a person in one
    team, so a person in two would otherwise act in whichever team the token lists first. None for a role or an email
    outside the roster."""
    if is_role(who):
        return None
    person, data = person_for(who), roster()
    orgs = data.get("organisations") or []
    if "/" in who:
        org = next(o for o in orgs if str(o["key"]) == who.partition("/")[0].strip().lower())
        team = str(org["teams"][0])
    else:
        team = next(iter(person.get("teams") or {}), "")
        org = next((o for o in orgs if team in o["teams"]), None)
    if not team or org is None:
        return None
    names = {str(t["id"]): str(t["name"]) for t in data.get("teams") or []}
    return team, role_accounts.staged_team_name(str(org["name"]), names.get(team, team))


def _staging_team(urls: dict[str, str], bearer: str, name: str) -> str | None:
    """The id of the team named `name` among the signed-in person's teams on staging."""
    r = httpx.get(f"{urls['platform']}/v1/me", headers={"Authorization": f"Bearer {bearer}"}, timeout=30)
    teams = ((r.json().get("data") or {}).get("teams") or []) if r.status_code == 200 else []
    return next((str(t["id"]) for t in teams if t.get("name") == name), None)


def _staging_file(name: str) -> dict[str, str]:
    path = Path(os.environ.get("OPS_STAGING_CONFIG") or Path.home() / ".config" / "ops-ai") / name
    if not path.is_file():
        raise Refused(f"api: {path} not found (docs/deploy/fly-staging.md)")
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {k.strip(): v.strip() for k, v in pairs}


def addresses(env: str) -> dict[str, str]:
    """Each service's base URL: the local stack's ports, or staging's one origin with /api/<service>."""
    if env == "staging":
        app = os.environ.get("STG_APP") or _staging_file("staging.env").get("STG_APP")
        if not app:
            raise Refused("api: STG_APP is not set in ~/.config/ops-ai/staging.env")
        return {svc: f"https://{app}.fly.dev/api/{svc}" for svc in PORTS}
    # A stack started with OPS_PORT_OFFSET (make up OPS_PORT_OFFSET=n) answers on every default port plus n.
    offset = int(os.environ.get("OPS_PORT_OFFSET") or 0)
    return {svc: f"http://127.0.0.1:{os.environ.get(var) or port + offset}" for svc, (var, port) in PORTS.items()}


def credentials(env: str, role: str) -> tuple[str, str]:
    """The role's email and password; the password goes only into the sign-in body."""
    if env == "staging":
        if role == "admin":
            admin = _staging_file("staging-admin.env")
            return admin["OPS_BOOTSTRAP_ADMIN_EMAIL"], admin["OPS_BOOTSTRAP_ADMIN_PASSWORD"]
        if not is_role(role):
            # A roster person has an account only once make seed-roles made it on a machine that keeps the file;
            # the address is the roster's, the password the file's.
            person = person_for(role)
            pid = str(person.get("id") or "")
            key = role_accounts.person_key(pid)
            kept = _staging_file("staging-roles.env") if pid else {}
            email, password = kept.get(f"{key}EMAIL"), kept.get(f"{key}PASSWORD")
            if not pid or not email or not password:
                raise Refused(
                    f"api: AS={role} has no account on staging; add the line STG_ROSTER=1 to staging-roles.env and run "
                    "make seed-roles ENV=staging on a machine that keeps it, then update the STAGING_ROLES_ENV secret "
                    "(the people of the organisation named for the tenant sign in by role there: AS=builder)"
                )
            return email, password
        # Staging runs outside dev mode, so the seeded dev people do not exist there; each member role has its own
        # account in staging-roles.env (deploy/fly/role_accounts.py). AS=team-admin is that file's admin.
        key = "ADMIN" if role == "team-admin" else role.upper().replace("-", "_")
        kept = _staging_file("staging-roles.env")
        email, password = kept.get(f"STG_ROLE_{key}_EMAIL"), kept.get(f"STG_ROLE_{key}_PASSWORD")
        if not email or not password:
            raise Refused(
                f"api: AS={role} has no account in staging-roles.env; use admin, team-admin, builder, approver, "
                "viewer or chat_user, and run make seed-roles ENV=staging for one that is missing"
            )
        return email, password
    # Seeded people sign in with the dev demo password; any other email is tried with it too.
    return email_for(role), Settings().platform_demo_password.get_secret_value()


def token(env: str, role: str, urls: dict[str, str], *, fresh: bool = False) -> dict[str, Any]:
    """The role's session (token, email, team), from the cache while it lasts, else from the password sign-in."""
    path = CACHE / cache_name(env, role)
    if not fresh and path.is_file():
        try:
            saved = json.loads(path.read_text())
            live = datetime.fromisoformat(saved["expiresAt"].replace("Z", "+00:00")).timestamp() > time.time() + 30
        except (ValueError, KeyError, TypeError):
            live = False  # an unreadable cache file is no cache
        # A token is good only at the platform-service that issued it: another stack signs with another key.
        if live and saved.get("platform") == urls["platform"]:
            return saved
    email, password = credentials(env, role)
    r = httpx.post(f"{urls['platform']}/v1/auth/sign-in", json={"email": email, "password": password}, timeout=30)
    if r.status_code != 200:
        raise Refused(f"api: {email} could not sign in ({r.status_code}): {r.text[:200]}")
    session = r.json()["data"]
    team = team_of(session["principal"])
    home = home_team(role)
    if home:
        team = (_staging_team(urls, session["token"], home[1]) if env == "staging" else home[0]) or team
    CACHE.mkdir(parents=True, exist_ok=True)
    saved = {
        "email": email,
        "team": team,
        "platform": urls["platform"],
        "token": session["token"],
        "expiresAt": session["expiresAt"],
    }
    path.write_text(json.dumps(saved))
    path.chmod(0o600)
    return saved


def service_for(path: str) -> str:
    """The service whose OpenAPI document holds the path, so a caller names a route and nothing else."""
    bare = path.split("?", 1)[0]
    held: list[str] = []
    for svc in PORTS:
        doc = ROOT / "services" / f"{svc}-service" / "openapi.json"
        templates = json.loads(doc.read_text()).get("paths", {}) if doc.is_file() else {}
        if any(re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", t), bare) for t in templates):
            held.append(svc)
    if len(held) == 1:
        return held[0]
    if held:
        raise Refused(f"api: {route(bare)} is in {' and '.join(held)}; name one with SVC=")
    raise Refused(f"api: no service's OpenAPI document holds {route(bare)}; name one with SVC=")


def call_api(args: argparse.Namespace) -> int:
    urls = addresses(args.env)
    svc = args.service or service_for(args.path)
    body = json.loads(args.body) if args.body else None
    for attempt in (0, 1):
        session = token(args.env, args.role, urls, fresh=attempt == 1)
        email = session["email"]
        headers = {"Authorization": f"Bearer {session['token']}"}
        team = args.team or session.get("team")
        if team:
            headers["X-Team-Id"] = team
        r = httpx.request(args.method.upper(), f"{urls[svc]}{args.path}", json=body, headers=headers, timeout=60)
        if r.status_code != 401 or attempt == 1:
            break
    acting = f", {team}" if team else ""
    print(f"{args.method.upper()} {svc}{route(args.path)} as {args.role} ({email}{acting}): {r.status_code}")
    try:
        print(json.dumps(r.json(), indent=2))
    except ValueError:
        print(r.text)
    return 0 if r.status_code < 400 else 1


def call_sdk(args: argparse.Namespace) -> int:
    # The SDK is a workspace member, so the repo's environment has it; outside the repo `pip install ./sdk/python`.
    from ops_ai import OpsAI  # noqa: PLC0415

    urls = addresses(args.env)
    session = token(args.env, args.role, urls)
    team = args.team or session.get("team")
    with OpsAI(base_url=urls["platform"], services=urls, access_token=session["token"], team=team) as ops:
        # The developer's own one-line call, as `python -c` would run it; nothing outside the command line reaches it.
        result = eval(args.call, {"ops": ops})
    print(json.dumps(result, indent=2, default=str))
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("api", "sdk"):
        s = sub.add_parser(name)
        if name == "api":
            s.add_argument("method")
            s.add_argument("path")
            s.add_argument("--body")
            s.add_argument("--service")
        else:
            s.add_argument("call")
        s.add_argument("--as", dest="role", default="admin")
        s.add_argument("--env", choices=("local", "staging"), default="local")
        s.add_argument("--team")
    args = p.parse_args(argv)
    try:
        return call_api(args) if args.cmd == "api" else call_sdk(args)
    except Refused as e:
        print(e.message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
