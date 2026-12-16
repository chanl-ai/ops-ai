"""One account per member role on any install, so walks, smokes and API calls can act as each role there.

    make seed-roles [ENV=local|staging]     seed, then check; run by make up and by make stg-deploy
    python3 deploy/fly/role_accounts.py check --platform <platform-service URL> [--dev]
    uv run python deploy/fly/role_accounts.py seed --platform <URL> --admin-env <file> [--generate]

Where the accounts come from depends on the install's mode:

- Dev mode (local stack, preview, ci-local): platform-service seeds services/platform-service/seed/people.json at
  boot and every seeded person signs in with the shared dev password (OPS_PLATFORM_DEMO_PASSWORD).
- Deployed (staging): `seed` invites any account the install lacks into its roles team, as the first admin, with the
  address and password in $OPS_STAGING_CONFIG/staging-roles.env (the GitHub secret STAGING_ROLES_ENV on a runner).
  There are two roles teams, so a use case can check what one team's people may do in the other: team 1's id is set by
  hand (STG_ROLES_TEAM, STG_ROLE_<ROLE>_*), team 2 is made by name on first use (STG_ROLES_TEAM_2, STG_ROLE2_<ROLE>_*).
  A file with no STG_ROLES_TEAM_2 skips team 2 unless --generate is given, so a runner's older file still deploys.
  Team 3 is the workspace's own Security team, which the seed never makes: it holds two accounts, an Admin and a
  Builder (STG_ROLES_TEAM_3, STG_ROLE3_ADMIN_*, STG_ROLE3_BUILDER_*), so a use case can sign in as the Security admin
  who decides module reviews and manages the allowed hosts, and as a member of the team who holds none of those cells.
  Its id is typed into the file by a person (Settings,
  Workspace names it), and that line is the opt-in: a file without it skips the team, with or without --generate, so
  a routine seed or walk never invites anyone there. Seed and check fail when the id is not the Security team the
  workspace names, and the seed leaves alone an address that already holds another role in the team.

A deployed install seeds no people and accepts no shared password, so the dev people do not exist on it.

`seed` is safe to run again: an account that is an active member with its role is left as it is. A role the file has no
lines for is refused, naming the fix, unless --generate is given (a person's machine only: it makes an address and a
password and appends them to the file; a runner's file is thrown away, so a deploy never invents one).
`check` signs in once as each role (wrong passwords lock an address) and reads /v1/me: it fails on a missing account, a
refused sign-in or another role in the team, and each FAIL line names its fix. It reads only.

Emails and passwords are never printed. Template: deploy/fly/staging-roles.env.example. Runbook:
docs/deploy/fly-staging.md, "Role accounts".
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import io
import json
import os
import secrets
import ssl
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SEED_DIR = ROOT / "services" / "platform-service" / "seed"
# The member roles of packages/ops_access (MEMBER_ROLES_BY_RANK). Fixed here, so a file that drops a role fails.
ROLES = ("admin", "builder", "approver", "viewer", "chat_user")
FILE = "staging-roles.env"
TEAM_KEY = "STG_ROLES_TEAM"
SEED_FIX = "make seed-roles ENV=staging"
# The roles-file line that opts the test organisations' people into the seed.
ROSTER_KEY = "STG_ROSTER"
# A roster person's account is made only by a seed whose roles file carries the opt-in line.
ROSTER_FIX = f"put {ROSTER_KEY}=1 in the roles file and {SEED_FIX}"


@dataclass(frozen=True)
class RolesTeam:
    """One roles team's keys in the file and the names its generated accounts take."""

    key: str
    role_key: str
    address: str
    # The name a team is made and found by: team 2 always, team 1 only when its id is missing and --generate is given
    # (after a database reset); otherwise team 1's id is typed into the file.
    name: str | None
    # The dev seed's team that stands in for it on a local stack (people.json).
    local: str
    # The roles that have an account in the team.
    roles: tuple[str, ...] = ROLES
    # The workspace's Security team: its id is typed into the file (the seed never makes it, and a routine seed never
    # opts in), it must be the team the workspace names, and the seed never changes a member's role there.
    security: bool = False


# Each team has its own addresses: an invitation to an address that has an account joins that person to the team, and
# one person in two teams would make every cross-team check pass for nothing. The Security team holds an Admin, who is
# a Security admin (decides module reviews, manages the allowed hosts: the cells the walks of those decisions need), and
# a Builder, who may only ask for them.
TEAMS = {
    1: RolesTeam(TEAM_KEY, "STG_ROLE_", "walk-", "Roles team 1", "team_ops"),
    2: RolesTeam("STG_ROLES_TEAM_2", "STG_ROLE2_", "walk2-", "Roles team 2", "team_security"),
    3: RolesTeam("STG_ROLES_TEAM_3", "STG_ROLE3_", "walk3-", None, "team_security", ("admin", "builder"), True),
}


@dataclass(frozen=True)
class Account:
    email: str
    password: str
    team: str


def roles_file() -> Path:
    return Path(os.environ.get("OPS_STAGING_CONFIG") or Path.home() / ".config" / "ops-ai") / FILE


def roster_file() -> Path:
    # OPS_ROSTER_FILE points at another roster, for the tests.
    return Path(os.environ.get("OPS_ROSTER_FILE") or SEED_DIR / "people.json")


class RosterRefused(Exception):
    """The roster cannot tell the install's own organisation from the test ones; nobody is seeded or checked."""


@dataclass(frozen=True)
class RosterPerson:
    """A roster person (people.json) in an organisation's teams, as they exist on a deployed install."""

    id: str
    email: str
    # Staging team name -> role. A team outside every organisation (the dev seed's Platform) is left out.
    teams: dict[str, str]

    @property
    def key(self) -> str:
        return person_key(self.id)


def person_key(person_id: str) -> str:
    """The prefix of a roster person's lines in the roles file; `make api AS=` reads them by the same prefix."""
    return f"STG_PERSON_{person_id.removeprefix('usr_').upper()}_"


def staged_team_name(organisation: str, team: str) -> str:
    """An organisation team's name on a deployed install; `make api AS=` picks the team by the same name."""
    return f"{organisation} - {team}"


def roster_people() -> list[RosterPerson]:
    """Every roster person who belongs to an organisation's team. On a deployed install each organisation team is
    made under '<organisation> - <team>', so it never meets a team the install already holds."""
    data = json.loads(roster_file().read_text())
    names = {str(t["id"]): str(t["name"]) for t in data["teams"]}
    # The organisation the tenant is named for is the install's own (the dev seed's bank): on staging its people are
    # the role accounts, so it is never seeded. Keyed on the name, so reordering the list cannot seed it.
    own = str((data.get("tenant") or {}).get("name") or "")
    every = data.get("organisations") or []
    if every and not any(o["name"] == own for o in every):
        # Failing closed: without the match the bank's people would be seeded as new test accounts.
        raise RosterRefused(f"no organisation in {roster_file()} is named for the tenant ({own or 'no name'})")
    orgs = [o for o in every if o["name"] != own]
    staged = {t: staged_team_name(str(o["name"]), names[t]) for o in orgs for t in o["teams"]}
    people = []
    for person in data["people"]:
        teams = {staged[t]: str(role) for t, role in person["teams"].items() if t in staged}
        if teams:
            people.append(RosterPerson(str(person["id"]), str(person["email"]), teams))
    return people


def read_env(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {k.strip(): v.strip() for k, v in pairs}


def deployed_account(values: dict[str, str], role: str, team: int = 1) -> Account | None:
    """The role's account in roles team `team` (a key of TEAMS) from staging-roles.env, or None when the team, the email
    or the password is missing."""
    keys = TEAMS[team]
    email = values.get(f"{keys.role_key}{role.upper()}_EMAIL", "")
    password = values.get(f"{keys.role_key}{role.upper()}_PASSWORD", "")
    team_id = values.get(keys.key, "")
    return Account(email, password, team_id) if email and password and team_id else None


def dev_account(role: str, team: int = 1) -> Account | None:
    """The role's seeded dev person: in team 1 the one dev-roles.json names, else the first person who holds only that
    role; in another team a person whose only team is that team's stand-in, holding that role (the dev seed has the
    second team's admin and an approver). A workspace admin (`everyTeam`) acts in every team, so it never stands in for
    one team's person."""
    named = json.loads((SEED_DIR / "dev-roles.json").read_text()).get(role) if team == 1 else None
    password = os.environ.get("OPS_PLATFORM_DEMO_PASSWORD") or "northfield-demo"
    for person in json.loads((SEED_DIR / "people.json").read_text())["people"]:
        teams = [t for t, held in person["teams"].items() if held == role and (team == 1 or t == TEAMS[team].local)]
        alone = len(person["teams"]) == 1 and not person.get("everyTeam")
        if teams and (person["email"] == named or (named is None and alone)):
            return Account(person["email"], password, teams[0])
    return None


def tls_context() -> ssl.SSLContext | None:
    """The context for staging calls: certifi's bundle when SSL_CERT_FILE is unset, because the python.org macOS build
    ships no CA store and cannot verify any host until its Install Certificates step runs. None (the default context)
    when SSL_CERT_FILE is set or certifi is not installed."""
    if os.environ.get("SSL_CERT_FILE"):
        return None
    try:
        cafile = importlib.import_module("certifi").where()
    except ImportError:
        return None
    return ssl.create_default_context(cafile=cafile)


def _call(platform: str, path: str, body: dict[str, Any] | None = None, token: str = "") -> tuple[int, Any]:
    headers = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    req = urllib.request.Request(
        platform + path, data=None if body is None else json.dumps(body).encode(), headers=headers
    )
    try:
        with urllib.request.urlopen(req, timeout=120, context=tls_context()) as r:
            return r.status, json.load(r).get("data")
    except urllib.error.HTTPError as e:
        return e.code, None


def problem_with(
    platform: str, role: str, who: Account | None, *, dev: bool, team_key: str = TEAM_KEY, security: bool = False
) -> str | None:
    """None when the role's account signs in and holds the role in its team (and, for `security`, the team is the one
    the workspace names as its Security team); else what is wrong and how to fix it."""
    if who is None:
        if dev:
            return "no seeded person holds it in services/platform-service/seed/people.json"
        return f"no account (or no {team_key}) in {roles_file()}; fix: {SEED_FIX}"
    status, session = _call(platform, "/v1/auth/sign-in", {"email": who.email, "password": who.password})
    if status != 200 or not session:
        if dev:
            return (
                f"sign-in answered {status}; platform-service seeds its people at boot; fix: make restart SVC=platform"
            )
        return (
            f"sign-in answered {status}; the account's password on this install differs from {roles_file()}; "
            "fix: reset it in the console (Settings, People) and put the new one in the file"
        )
    status, me = _call(platform, "/v1/me", token=session["token"])
    if status != 200 or not me:
        return f"signed in, but /v1/me answered {status}; the session platform issued is not accepted"
    if security and me.get("securityTeamId") != who.team:
        return (
            f"{who.team} is not this workspace's Security team ({team_key} in {roles_file()}); "
            "put the id that Settings, Workspace names there"
        )
    held = next((t.get("role") for t in me.get("teams") or [] if t.get("id") == who.team), None)
    if held != role:
        fix = "make restart SVC=platform" if dev else SEED_FIX
        return f"signed in, but holds {held or 'no role'} in {who.team}, not {role}; fix: {fix}"
    return None


def check(platform: str, *, dev: bool) -> int:
    values = {} if dev else read_env(roles_file())
    failed = 0
    # A local stack's other teams have only a few dev people, so dev mode checks team 1's roles.
    for n, keys in {1: TEAMS[1]}.items() if dev else TEAMS.items():
        if n != 1 and not values.get(keys.key):
            print(f"SKIP team {n}: no {keys.key} in {roles_file()}; fix: {SEED_FIX}", flush=True)
            continue
        named = "" if n == 1 else f" (team {n})"
        for role in keys.roles:
            who = dev_account(role) if dev else deployed_account(values, role, n)
            problem = problem_with(platform, role, who, dev=dev, team_key=keys.key, security=keys.security and not dev)
            failed += problem is not None
            print(
                f"FAIL role {role}{named}: {problem}" if problem else f"ok role {role}{named} signs in and holds it",
                flush=True,
            )
    if not dev:
        failed += _check_roster(platform, values)
    return failed


def _check_roster(platform: str, values: dict[str, str]) -> int:
    """Each roster person with lines signs in and holds their role in each of their organisation teams, by name."""
    failed = 0
    try:
        people = roster_people()
    except RosterRefused as refused:
        print(f"FAIL roster: {refused}", flush=True)
        return 1
    for person in people:
        email, password = values.get(f"{person.key}EMAIL", ""), values.get(f"{person.key}PASSWORD", "")
        if not email or not password:
            print(f"SKIP person {person.id}: no {person.key}* in {roles_file()}; fix: {ROSTER_FIX}", flush=True)
            continue
        status, session = _call(platform, "/v1/auth/sign-in", {"email": email, "password": password})
        me = _call(platform, "/v1/me", token=session["token"])[1] if status == 200 and session else None
        held = {str(t.get("name")): t.get("role") for t in (me or {}).get("teams") or []}
        wrong = [f"{name} ({held.get(name) or 'no role'}, not {role})" for name, role in person.teams.items()
                 if held.get(name) != role]  # fmt: skip
        # The seed never resets an active member's password, and each wrong one counts toward the sign-in lockout, so a
        # refused sign-in is fixed in the console; a wrong role is fixed by the seed, which sets the roster's role.
        fix = (
            f"reset the password in the console (Settings, People) and put it in {person.key}PASSWORD in {roles_file()}"
            if me is None
            else ROSTER_FIX
        )
        problem = f"sign-in answered {status}" if me is None else ", ".join(wrong)
        failed += bool(problem)
        said = f"FAIL person {person.id}: {problem}; fix: {fix}" if problem else f"ok person {person.id}"
        print(said, flush=True)
    return failed


def seed(platform: str, admin_env: Path, *, generate: bool) -> int:
    """Invites each role account the deployed install lacks, in each roles team; returns how many roles could not be
    seeded. Writes only the lines it made to the roles file (mode 600), so a second run leaves the file as it was."""
    # sample_team owns teams and invitations (ensure_team, ensure_members); it needs httpx, so this half runs under uv.
    sys.path.insert(0, str(ROOT / "scripts"))
    import sample_team  # noqa: PLC0415

    admin_values = sample_team.read_env(admin_env)
    admin_email = admin_values["OPS_BOOTSTRAP_ADMIN_EMAIL"]
    path = roles_file()
    values = read_env(path)
    team = os.environ.get(TEAM_KEY) or values.get(TEAM_KEY, "")
    if not team and generate:
        # A reset database has no team 1; the first admin makes it by name (found again on a later run).
        first = sample_team.sign_in({"platform": platform}, admin_email, admin_values["OPS_BOOTSTRAP_ADMIN_PASSWORD"])
        team = sample_team.ensure_team(first, {"name": TEAMS[1].name})
    if not team:
        print(f"seed-roles: {TEAM_KEY} is not set in {path} (deploy/fly/staging-roles.env.example)", file=sys.stderr)
        return 1
    urls = {"platform": platform}
    admin = sample_team.sign_in(urls, admin_email, admin_values["OPS_BOOTSTRAP_ADMIN_PASSWORD"], team)
    new_lines = [] if values.get(TEAM_KEY) else [f"{TEAM_KEY}={team}"]
    values = values | {TEAM_KEY: team}
    failed = 0
    for n, keys in TEAMS.items():
        if n != 1 and not values.get(keys.key):
            if keys.name is None:
                # The workspace's own team: only a typed id opts in, never --generate, which every routine seed and
                # staging screen walk passes.
                print(f"SKIP team {n}: no {keys.key} in {path}; type the Security team's id there to have it seeded")
                continue
            if not generate:
                print(f"SKIP team {n}: no {keys.key} in {path}; {SEED_FIX} on a machine that keeps the file makes it")
                continue
            # Found by name on a run whose file lost the line, so a second team is never made twice.
            values[keys.key] = sample_team.ensure_team(admin, {"name": keys.name})
            new_lines.append(f"{keys.key}={values[keys.key]}")
            # A token names its teams when it is issued; the one signed in above predates this team, so every
            # invitation into it would answer 403 team_forbidden (ops_identity/resolve.py `_pick_team`).
            admin = sample_team.sign_in(urls, admin_email, admin_values["OPS_BOOTSTRAP_ADMIN_PASSWORD"], team)
        if keys.security:
            try:
                workspace_security = sample_team.data(admin("platform").get("/v1/me")).get("securityTeamId")
            except sample_team.Refused as refused:
                # A crash here would lose the accounts the earlier teams just had invited: their lines are written
                # to the file only after every team is done.
                failed += 1
                why = refused.code or refused.status
                print(f"FAIL team {n}: the workspace's Security team could not be read ({why})")
                continue
            if values[keys.key] != workspace_security:
                failed += 1
                print(
                    f"FAIL team {n}: {keys.key} ({values[keys.key]}) in {path} is not this workspace's Security team; "
                    "put the id that Settings, Workspace names there"
                )
                continue
        made, lost = _seed_team(sample_team, admin, values, n, admin_email.rpartition("@")[2], generate=generate)
        new_lines += made
        failed += lost
    # Kept before the roster runs, so a roster failure cannot lose the role accounts made above.
    _keep(path, new_lines)
    if values.get(ROSTER_KEY) != "1":
        # Like team 3, only a typed line opts in: every routine seed and staging screen walk passes --generate.
        print(f"SKIP roster: no {ROSTER_KEY}=1 in {path}; type that line there to have the test organisations seeded")
        return failed
    failed += _seed_roster(
        sample_team,
        admin,
        values,
        generate=generate,
        again=lambda: sample_team.sign_in(urls, admin_email, admin_values["OPS_BOOTSTRAP_ADMIN_PASSWORD"], team),
    )
    return failed


def _keep(path: Path, lines: list[str]) -> None:
    """Appends `lines` to the roles file (mode 600)."""
    if not lines:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    # Created at 600, so a password is never readable by others between the write and a chmod.
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a") as f:
        f.write("\n".join(lines) + "\n")
    path.chmod(0o600)  # an existing file made under another umask


def _seed_team(
    sample_team: Any, admin: Any, values: dict[str, str], n: int, domain: str, *, generate: bool
) -> tuple[list[str], int]:
    """Team `n`'s missing accounts invited; returns the file lines it made and how many roles failed."""
    keys, path = TEAMS[n], roles_file()
    team = values[keys.key]
    named = "" if n == 1 else f" (team {n})"
    new_lines: list[str] = []
    failed = 0
    for role in keys.roles:
        who = deployed_account(values, role, n)
        made = who is None
        if who is None:
            if not generate:
                failed += 1
                print(f"FAIL role {role}{named}: no account in {path}; fix: {SEED_FIX} on a machine that keeps it")
                continue
            who = Account(f"{keys.address}{role.replace('_', '-')}@{domain}", secrets.token_urlsafe(18), team)
        if keys.security:
            try:
                held = _role_held(sample_team, admin, team, who.email)
            except sample_team.Refused as refused:
                failed += 1
                why = refused.code or refused.status
                print(f"FAIL role {role}{named}: the team's members could not be read ({why}); nobody was invited")
                continue
            if held not in (None, role):
                # ensure_members would set the file's role on an active member and delete a pending invitation; in
                # the Security team that could demote an admin whose address the file names.
                failed += 1
                print(
                    f"FAIL role {role}{named}: the account in {keys.role_key}{role.upper()}_EMAIL already holds {held} "
                    "in this team, and the seed does not change a Security-team member's role; name another address "
                    "in the file or change the role in the console"
                )
                continue
        try:
            # ensure_members prints the address; a deploy log is public, so its lines are kept out of it.
            with contextlib.redirect_stdout(io.StringIO()) as said:
                sample_team.ensure_members(admin, team, [(who.email, role)], who.password)
        except sample_team.Refused as refused:
            failed += 1
            if refused.code == "team_forbidden":
                # The id in the file belongs to another database (a reset drops every team); no password is wrong.
                print(
                    f"FAIL role {role}{named}: team {team} ({keys.key} in {path}) is not a team of this install; "
                    f"remove its line and {SEED_FIX} again, then update the STAGING_ROLES_ENV secret"
                )
                continue
            print(
                f"FAIL role {role}{named}: the invitation was refused ({refused.code}); the address may have an "
                f"account with another password: reset it in the console and put it in {path}"
            )
            continue
        if made and not said.getvalue().startswith("FAIL"):
            new_lines += [
                f"{keys.role_key}{role.upper()}_EMAIL={who.email}",
                f"{keys.role_key}{role.upper()}_PASSWORD={who.password}",
            ]
        state = said.getvalue().split(" ", 1)[0]
        if state == "FAIL":
            failed += 1
            print(f"FAIL role {role}{named}: no invitation was made for it", flush=True)
            continue
        print(f"{state} role {role}{named}", flush=True)
    return new_lines, failed


def _seed_roster(sample_team: Any, admin: Any, values: dict[str, str], *, generate: bool, again: Any) -> int:
    """Each roster person's account invited into their organisation teams; returns how many people failed. A person
    with no lines is made only with --generate; a runner prints SKIP, so a deploy stays green. A made person's lines
    are written the moment the account exists, because its password is shown nowhere else and a later failure would
    lose it."""
    path = roles_file()
    todo: list[tuple[RosterPerson, str, bool]] = []
    try:
        people = roster_people()
    except RosterRefused as refused:
        print(f"FAIL roster: {refused}; nobody invited", flush=True)
        return 1
    for person in people:
        password = values.get(f"{person.key}PASSWORD", "")
        if values.get(f"{person.key}EMAIL") and password:
            todo.append((person, password, False))
        elif generate:
            todo.append((person, secrets.token_urlsafe(18), True))
        else:
            print(
                f"SKIP person {person.id}: no {person.key}* in {path}; {ROSTER_FIX} on a machine that keeps the file",
                flush=True,
            )
    if not todo:
        return 0
    failed = 0
    try:
        names = sorted({t for p, _, _ in todo for t in p.teams})
        ids = {name: sample_team.ensure_team(admin, {"name": name}) for name in names}
    except sample_team.Refused as refused:
        print(f"FAIL roster: an organisation team could not be made ({refused.code or refused.status}); nobody invited")
        return len(todo)
    # A token names its teams when it is issued, so invitations into a team made above need a fresh one.
    admin = again()
    for person, password, made in todo:
        problem = None
        kept = not made
        for name, role in person.teams.items():
            try:
                # ensure_members prints the address; a deploy log is public, so its lines are kept out of it.
                with contextlib.redirect_stdout(io.StringIO()) as said:
                    sample_team.ensure_members(admin, ids[name], [(person.email, role)], password)
            except sample_team.Refused as refused:
                problem = f"the invitation into {name} was refused ({refused.code or refused.status})"
                break
            state = said.getvalue().split(" ", 1)[0]
            if state == "FAIL":
                problem = f"no invitation was made into {name}"
                break
            # An active member keeps the password they have (FOUND, or MADE with only a role change), so the generated
            # one would never sign in.
            if not kept and (state == "FOUND" or " -> " in said.getvalue()):
                problem = (
                    f"the account already exists in {name} with a password the seed did not set; reset it in the "
                    f"console (Settings, People) and put {person.key}EMAIL and {person.key}PASSWORD in {roles_file()}"
                )
                break
            if not kept:
                _keep(roles_file(), [f"{person.key}EMAIL={person.email}", f"{person.key}PASSWORD={password}"])
                kept = True
        if problem:
            failed += 1
            print(f"FAIL person {person.id}: {problem}", flush=True)
            continue
        print(f"{'MADE' if made else 'FOUND'} person {person.id}", flush=True)
    return failed


def _role_held(sample_team: Any, admin: Any, team: str, email: str) -> str | None:
    """The role `email` holds, or is invited with, in `team`; None when the address has no row there."""
    on_team = sample_team.Session(admin.urls, admin.token, admin.email, team)
    rows = sample_team.every_row(on_team("platform"), "/v1/settings/members")
    return next((str(m["role"]) for m in rows if str(m["email"]).lower() == email.lower()), None)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "seed"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--platform", required=True, help="platform-service's public URL, e.g. <origin>/api/platform")
        cmd.add_argument("--dev", action="store_true", help="a dev-mode install: the seeded people, the dev password")
    sub.choices["seed"].add_argument("--admin-env", type=Path, help="the first admin's env file (deployed installs)")
    sub.choices["seed"].add_argument("--generate", action="store_true", help="make an account for a role with no lines")
    args = ap.parse_args()
    platform = args.platform.rstrip("/")
    if args.cmd == "check":
        return check(platform, dev=args.dev)
    if args.dev:
        # platform-service seeded these people when it started; there is nothing to invite.
        return check(platform, dev=True)
    if not args.admin_env:
        ap.error("seed needs --admin-env on a deployed install")
    return seed(platform, args.admin_env, generate=args.generate) or check(platform, dev=False)


if __name__ == "__main__":
    sys.exit(main())
