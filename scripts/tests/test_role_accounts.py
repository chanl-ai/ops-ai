"""Role accounts on a deployed install (deploy/fly/role_accounts.py, scripts/api_as.py), by failure mode: an account
that cannot sign in passes the deploy; a role with no account is skipped quietly; an account holding another role
counts as that role; `make api ENV=staging AS=<role>` has no account to use or refuses without naming the fix; the
seed invites a person who is already a member, skips one who is not, invents an account on a runner, or prints an
address into a public deploy log.
The install is a stub at the HTTP edge; the real one is checked by `make roles-check ENV=staging`."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import socket
import ssl
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
TEAM = "team_demo"
# North Valley Clinics in the roster fixture: role, name, address. The builder is also in the Billing team.
NORTH = (
    ("admin", "Ada Okoro", "a.okoro@clinic.example"),
    ("builder", "Bo Lindqvist", "b.lindqvist@clinic.example"),
    ("approver", "Cy Dahl", "c.dahl@clinic.example"),
    ("viewer", "Di Fernandes", "d.fernandes@clinic.example"),
    ("chat_user", "Eli Grant", "e.grant@clinic.example"),
)


def load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


role_accounts = load("role_accounts", ROOT / "deploy" / "fly" / "role_accounts.py")


class Install:
    """A platform-service that knows `people` (email -> password, role held in TEAM) and records each sign-in."""

    def __init__(self, people: dict[str, tuple[str, str]]) -> None:
        self.people = people
        self.sign_ins: list[str] = []
        self.members: list[dict[str, str]] = []
        self.invited: list[tuple[str, str]] = []
        self.accepted: list[tuple[str, str]] = []
        # The second roles team: made by name, its members kept apart from TEAM's (rows with no "team" are TEAM's).
        self.teams: list[dict[str, str]] = []
        self.team_posts: list[str] = []
        self.pending: dict[str, tuple[str, str]] = {}
        # An invitation to these addresses never gets an answer (the network or the install dies mid-call), and one to
        # these (address, team name) pairs is refused with a 400.
        self.drop: set[str] = set()
        self.refuse: set[tuple[str, str]] = set()
        install = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, status: int, data: Any) -> None:
                body = json.dumps({"data": data}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def forbidden(self) -> bool:
                """403 team_forbidden (identity/resolve.py) when X-Team-Id names a team the token was issued before."""
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                issued = int(token.split("#")[1]) if "#" in token else len(install.teams)
                later = [t["id"] for t in install.teams[issued:]]
                if self.headers.get("X-Team-Id") in later:
                    self.reply(403, {"code": "team_forbidden"})
                    return True
                return False

            def do_POST(self) -> None:
                sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.startswith("/v1/settings/members") and self.forbidden():
                    return None
                if self.path == "/v1/settings/teams":
                    install.team_posts.append(sent["name"])
                    install.teams.append(
                        {"id": f"team_{len(install.teams) + 2}", "name": sent["name"], "status": "active"}
                    )
                    return self.reply(201, install.teams[-1])
                if self.path == "/v1/settings/members/role":
                    for member in install.members:
                        if member["id"] in sent["ids"]:
                            member["role"] = sent["role"]
                    return self.reply(200, {})
                if self.path == "/v1/settings/members/invite":
                    if sent["emails"][0] in install.drop:
                        self.connection.shutdown(socket.SHUT_RDWR)
                        return None
                    team = next((t["name"] for t in install.teams if t["id"] == self.headers.get("X-Team-Id")), "")
                    if (sent["emails"][0], team) in install.refuse:
                        return self.reply(400, None)
                    install.invited.append((sent["emails"][0], sent["role"]))
                    install.pending[sent["emails"][0]] = (self.headers.get("X-Team-Id") or TEAM, sent["role"])
                    return self.reply(200, {"invites": [{"token": sent["emails"][0]}]})
                if self.path.startswith("/v1/invites/"):
                    email = self.path.split("/")[3]
                    install.accepted.append((email, sent["password"]))
                    team, role = install.pending.pop(email)
                    install.members.append(
                        {"id": email, "email": email, "role": role, "status": "active", "team": team}
                    )
                    return self.reply(200, {})
                install.sign_ins.append(sent["email"])
                known = install.people.get(sent["email"])
                if known and known[0] == sent["password"]:
                    # The real token names its teams when it is issued: a team made later is not in it.
                    self.reply(200, {"token": f"{sent['email']}#{len(install.teams)}"})
                else:
                    self.reply(401, None)

            def do_GET(self) -> None:
                if self.path.startswith("/v1/settings/teams"):
                    return self.reply(200, {"data": install.teams})
                if self.path.startswith("/v1/settings/members"):
                    if self.forbidden():
                        return None
                    # Two rows a page, so a member on a later page is found only by a caller that reads every page.
                    page = int(self.path.split("page=")[1].split("&")[0])
                    team = self.headers.get("X-Team-Id") or TEAM
                    mine = [m for m in install.members if m.get("team", TEAM) == team]
                    rows = mine[(page - 1) * 2 : page * 2]
                    return self.reply(200, {"data": rows, "pagination": {"hasNext": page * 2 < len(mine)}})
                email = self.headers["Authorization"].removeprefix("Bearer ").split("#")[0]
                self.reply(200, {"teams": [{"id": TEAM, "role": install.people[email][1]}]})

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"


def roles_file(tmp: Path, monkeypatch: pytest.MonkeyPatch, roles: dict[str, str]) -> None:
    """staging-roles.env with `<role>@x` / the given password for each role."""
    lines = [f"STG_ROLES_TEAM={TEAM}"]
    for role, password in roles.items():
        lines += [f"STG_ROLE_{role.upper()}_EMAIL={role}@x", f"STG_ROLE_{role.upper()}_PASSWORD={password}"]
    (tmp / "staging-roles.env").write_text("\n".join(lines) + "\n")
    (tmp / "staging.env").write_text("STG_APP_PREFIX=stub\nSTG_APP=stub\nSTG_DB_APP=stub-db\n")
    monkeypatch.setenv("OPS_STAGING_CONFIG", str(tmp))


def north_roster(
    tmp: Path, monkeypatch: pytest.MonkeyPatch, *, four_organisations: bool = False, opt_in: bool = True
) -> list[dict[str, Any]]:
    """A people.json with the install's own bank (the organisation the tenant is named for) first, as in the repo's
    roster, and North Valley Clinics second: Patient Services (home) holds one person per role and Billing holds the
    builder too. With `four_organisations`, Meridian Mutual and Atlas Freight follow and the bank is listed after North,
    so only its name, not its place in the list, marks it as the install's own. Returns North's people.
    OPS_ROSTER_FILE points the seed and `AS=` at it instead of the repo's roster. `opt_in` adds STG_ROSTER=1 to the
    roles file (call roles_file first), the line that has the seed and the check take the roster's people at all."""
    people = [
        {"id": f"usr_north_{role}", "name": name, "email": mail, "teams": {"team_pat": role}}
        for role, name, mail in NORTH
    ]
    people[1]["teams"]["team_bill"] = "builder"
    bank = {"id": "usr_admin", "name": "Priya Shah", "email": "p.shah@bank.example", "teams": {"team_ops": "admin"}}
    harbor = {"key": "harbor", "name": "Harbor & Pine Bank", "industry": "Banking", "teams": ["team_ops"]}
    north = {
        "key": "north",
        "name": "North Valley Clinics",
        "industry": "Healthcare",
        "teams": ["team_pat", "team_bill"],
    }
    roster: dict[str, Any] = {
        "tenant": {"id": "local", "name": "Harbor & Pine Bank", "allowedDomains": []},
        "owner": "usr_admin",
        "organisations": [harbor, north],
        "teams": [
            {"id": "team_ops", "name": "Operations", "ownerGroups": [], "scope": "all"},
            {"id": "team_pat", "name": "Patient Services", "ownerGroups": [], "scope": "all"},
            {"id": "team_bill", "name": "Billing", "ownerGroups": [], "scope": "all"},
        ],
        "people": [bank, *people],
    }
    if four_organisations:
        roster["organisations"] = [
            north,
            harbor,
            {"key": "meridian", "name": "Meridian Mutual", "industry": "Insurance", "teams": ["team_claims"]},
            {"key": "atlas", "name": "Atlas Freight", "industry": "Logistics", "teams": ["team_care"]},
        ]
        roster["teams"] += [
            {"id": "team_claims", "name": "Claims Intake", "ownerGroups": [], "scope": "all"},
            {"id": "team_care", "name": "Customer Care", "ownerGroups": [], "scope": "all"},
        ]
        roster["people"] += [
            {"id": "usr_meridian_admin", "name": "Fay Moreau", "email": "f.moreau@mutual.example",
             "teams": {"team_claims": "admin"}},
            {"id": "usr_atlas_admin", "name": "Gus Haddad", "email": "g.haddad@freight.example",
             "teams": {"team_care": "admin"}},
        ]  # fmt: skip
    (tmp / "roster.json").write_text(json.dumps(roster))
    monkeypatch.setenv("OPS_ROSTER_FILE", str(tmp / "roster.json"))
    if opt_in:
        with (tmp / "staging-roles.env").open("a") as f:
            f.write("STG_ROSTER=1\n")
    return people


def test_refused_missing_and_wrong_role_accounts_each_fail_with_their_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # admin is fine; builder's password differs on the install; approver holds viewer; chat_user has no entry.
    install = Install(
        {
            "admin@x": ("pw", "admin"),
            "builder@x": ("other", "builder"),
            "approver@x": ("pw", "viewer"),
            "viewer@x": ("pw", "viewer"),
        }
    )
    roles_file(tmp_path, monkeypatch, dict.fromkeys(("admin", "builder", "approver", "viewer"), "pw"))

    failed = role_accounts.check(install.origin, dev=False)

    out = capsys.readouterr().out.splitlines()
    assert failed == 3
    assert out[0].startswith("ok role admin") and out[3].startswith("ok role viewer")
    assert out[1].startswith("FAIL role builder: sign-in answered 401") and "reset it in the console" in out[1]
    assert out[2].startswith("FAIL role approver: signed in, but holds viewer")
    assert out[4].startswith("FAIL role chat_user: no account") and "make seed-roles ENV=staging" in out[4]
    # One sign-in per account that has an entry and none for the role without one: wrong passwords lock an address.
    assert install.sign_ins == ["admin@x", "builder@x", "approver@x", "viewer@x"]


def test_api_as_on_staging_uses_the_role_account_and_names_the_fix_for_a_missing_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import api_as  # noqa: PLC0415

    # The viewer role account exists, so a roster viewer with no lines of their own must not fall back to it.
    roles_file(tmp_path, monkeypatch, {"builder": "pw", "admin": "pw2", "viewer": "viewer-pw"})
    north = north_roster(tmp_path, monkeypatch)
    ada = north[0]
    with (tmp_path / "staging-roles.env").open("a") as f:
        f.write(f"STG_PERSON_NORTH_ADMIN_EMAIL={ada['email']}\nSTG_PERSON_NORTH_ADMIN_PASSWORD=north-admin-pw\n")
    (tmp_path / "staging-admin.env").write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=pw0\n")

    # The old names keep their accounts, and the roster's admin is another account than the roles team's admin.
    assert api_as.credentials("staging", "builder") == ("builder@x", "pw")
    assert api_as.credentials("staging", "team-admin") == ("admin@x", "pw2")
    assert api_as.credentials("staging", "admin") == ("first@x", "pw0")
    assert api_as.credentials("staging", "north/admin") == (ada["email"], "north-admin-pw")
    with pytest.raises(api_as.Refused) as refused:
        api_as.credentials("staging", "chat_user")
    assert "make seed-roles ENV=staging" in refused.value.message

    # A roster person with no lines is refused naming the seed; nothing is signed in or written, and no password is
    # printed. The session cache is a fresh folder, so a file in it would be a sign-in.
    sent: list[str] = []

    def stub(method: str, url: str, **_: Any) -> httpx.Response:
        sent.append(f"{method} {url}")
        return httpx.Response(401, json={}, request=httpx.Request(method, url))

    monkeypatch.setattr(api_as.httpx, "post", lambda url, **kw: stub("POST", url, **kw))
    monkeypatch.setattr(api_as.httpx, "request", stub)
    monkeypatch.setattr(api_as, "CACHE", tmp_path / "tokens")
    monkeypatch.setenv("STG_APP", "stub")
    kept = (tmp_path / "staging-roles.env").read_bytes()
    capsys.readouterr()

    assert (
        api_as.main(["api", "GET", "/v1/me", "--as", "north/viewer", "--env", "staging", "--service", "platform"]) == 2
    )

    said = capsys.readouterr()
    assert said.out == "" and len(said.err.strip().splitlines()) == 1, said
    assert said.err.startswith("api: AS=north/viewer") and "make seed-roles ENV=staging" in said.err, said.err
    assert "viewer-pw" not in said.err and "north-admin-pw" not in said.err
    assert sent == [] and not (tmp_path / "tokens").exists()
    assert (tmp_path / "staging-roles.env").read_bytes() == kept


def test_api_as_a_person_in_two_teams_acts_in_the_organisations_home_team_unless_team_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The sign-in names a default team only for a person in one team (identity/auth.py), so Bo, the builder of North's
    # Patient Services and Billing, would act in whichever team his token lists first: Billing here.
    sys.path.insert(0, str(ROOT / "scripts"))
    import api_as  # noqa: PLC0415

    roles_file(tmp_path, monkeypatch, {})
    bo = north_roster(tmp_path, monkeypatch)[1]
    with (tmp_path / "staging-roles.env").open("a") as f:
        f.write(f"STG_PERSON_NORTH_BUILDER_EMAIL={bo['email']}\nSTG_PERSON_NORTH_BUILDER_PASSWORD=bo-pw\n")
    # Staging ids are the install's own; the team's name ('<organisation> - <team>') is how /v1/me tells them apart.
    teams = {"local": ("team_pat", "team_bill"), "staging": ("team_stg_pat", "team_stg_bill")}
    me = {
        "teams": [
            {"id": "team_stg_bill", "name": "North Valley Clinics - Billing", "role": "builder"},
            {"id": "team_stg_pat", "name": "North Valley Clinics - Patient Services", "role": "builder"},
        ]
    }
    acted: list[dict[str, str]] = []

    def stub(method: str, url: str, **kw: Any) -> httpx.Response:
        if url.endswith("/v1/auth/sign-in"):
            home, billing = teams["staging" if "stub.fly.dev" in url else "local"]
            principal = {"teamIds": [billing, home]}
            body: dict[str, Any] = {"token": "t", "expiresAt": "2099-01-01T00:00:00Z", "principal": principal}
        else:
            acted.append(kw.get("headers") or {})
            body = me
        return httpx.Response(200, json={"data": body}, request=httpx.Request(method, url))

    monkeypatch.setattr(api_as.httpx, "post", lambda url, **kw: stub("POST", url, **kw))
    monkeypatch.setattr(api_as.httpx, "get", lambda url, **kw: stub("GET", url, **kw))
    monkeypatch.setattr(api_as.httpx, "request", stub)
    monkeypatch.setattr(api_as, "CACHE", tmp_path / "tokens")
    monkeypatch.setenv("STG_APP", "stub")

    def acts_in(env: str, *extra: str) -> str | None:
        acted.clear()
        argv = ["api", "GET", "/v1/me", "--as", "north/builder", "--env", env, "--service", "platform", *extra]
        assert api_as.main(argv) == 0, capsys.readouterr().err
        return acted[-1].get("X-Team-Id")

    for env, (patients, billing) in teams.items():
        assert acts_in(env) == patients, f"ENV={env}: AS=north/builder did not act in North's home team"
        assert acts_in(env, "--team", billing) == billing, f"ENV={env}: TEAM= did not override the home team"


def test_seed_invites_only_the_missing_account_and_never_invents_or_prints_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install = Install({"first@x": ("admin-pw", "admin")})
    # admin, builder and approver are active members, approver on the second page; viewer is not a member; chat_user
    # has no lines in the file.
    install.members = [
        {"id": f"m{n}", "email": f"{role}@x", "role": role, "status": "active"}
        for n, role in enumerate(("admin", "builder", "approver"))
    ]
    roles_file(tmp_path, monkeypatch, dict.fromkeys(("admin", "builder", "approver", "viewer"), "file-pw"))
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")

    failed = role_accounts.seed(install.origin, admin_env, generate=False)

    out = capsys.readouterr().out
    assert install.invited == [("viewer@x", "viewer")]
    assert install.accepted == [("viewer@x", "file-pw")]
    assert failed == 1 and "FAIL role chat_user: no account" in out
    assert "FOUND role approver" in out and "MADE role viewer" in out
    assert "@x" not in out
    # A runner's file (the STAGING_ROLES_ENV secret) may predate the second team: it is skipped, never invented.
    assert "SKIP team 2" in out and install.team_posts == []


def test_a_second_seed_run_makes_no_team_no_account_and_leaves_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install = Install({"first@x": ("admin-pw", "admin")})
    roles_file(tmp_path, monkeypatch, {})
    north = north_roster(tmp_path, monkeypatch, four_organisations=True)
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")
    path = tmp_path / "staging-roles.env"

    assert role_accounts.seed(install.origin, admin_env, generate=True) == 0
    written = path.read_bytes()
    values = role_accounts.read_env(path)
    second = values["STG_ROLES_TEAM_2"]
    made = list(install.invited)
    posts = list(install.team_posts)
    assert second != TEAM
    # Roles team 2 and the four organisation teams, each '<organisation> - <team>', are made once, and none for the
    # install's own bank (Harbor & Pine Bank), which the roster lists after North: it is the organisation the tenant
    # is named for, not the first one listed. The Install fake answers 403 team_forbidden for a team made after the
    # token was issued, so a seed that does not sign in again after making them fails below.
    assert sorted(posts) == [
        "Atlas Freight - Customer Care",
        "Meridian Mutual - Claims Intake",
        "North Valley Clinics - Billing",
        "North Valley Clinics - Patient Services",
        "Roles team 2",
    ], posts
    # Each team has its own account per role, with its own address: one person in both teams would make every
    # cross-team check pass for nothing.
    by_team = {t: sorted(m["role"] for m in install.members if m["team"] == t) for t in (TEAM, second)}
    assert by_team == {TEAM: sorted(role_accounts.ROLES), second: sorted(role_accounts.ROLES)}
    assert {values[f"STG_ROLE2_{r.upper()}_EMAIL"] for r in role_accounts.ROLES}.isdisjoint(
        values[f"STG_ROLE_{r.upper()}_EMAIL"] for r in role_accounts.ROLES
    )
    # North's people are invited with their roles: one per role in Patient Services, the builder also in Billing, no
    # one twice in a team. Their lines are STG_PERSON_<id without usr_>_*, with the roster's own address.
    ids = {part: next(t["id"] for t in install.teams if part in t["name"]) for part in ("Patient Services", "Billing")}
    held = {part: sorted(m["role"] for m in install.members if m["team"] == tid) for part, tid in ids.items()}
    assert held == {"Patient Services": sorted(role_accounts.ROLES), "Billing": ["builder"]}
    rows = [(m["email"], m["team"]) for m in install.members]
    assert len(rows) == len(set(rows))
    for person in north:
        key = person["id"].removeprefix("usr_").upper()
        assert values[f"STG_PERSON_{key}_EMAIL"] == person["email"] and values[f"STG_PERSON_{key}_PASSWORD"]
    # The addresses and passwords go only to the roles file, mode 600, never to the (public) deploy log.
    out = capsys.readouterr().out
    assert path.stat().st_mode & 0o777 == 0o600
    assert not [v for k, v in values.items() if k.endswith(("_EMAIL", "_PASSWORD")) and v in out]

    assert role_accounts.seed(install.origin, admin_env, generate=True) == 0

    assert install.team_posts == posts and install.invited == made
    assert path.read_bytes() == written

    # A runner's file is the roles lines without the roster's, and a runner never generates: the roster's people, who
    # are on the install already, print SKIP, the seed stays green, and nothing is invited, made or written.
    runner = "".join(line for line in written.decode().splitlines(keepends=True) if "STG_PERSON_" not in line)
    path.write_text(runner)
    capsys.readouterr()

    assert role_accounts.seed(install.origin, admin_env, generate=False) == 0

    said = capsys.readouterr().out
    assert "FAIL" not in said
    assert [s for s in said.splitlines() if s.startswith("SKIP") and not s.startswith("SKIP team 3")], said
    assert install.team_posts == posts and install.invited == made
    assert path.read_text() == runner


def test_a_roster_with_no_organisation_named_for_the_tenant_seeds_none_of_it_and_the_repos_roster_seeds_fifteen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The install's own organisation is the one named for the tenant. A tenant renamed, or with no name, leaves nothing
    # to skip, and a seed that then took every organisation would make the bank's team and people as if they were new.
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")
    for tenant in ({"id": "local", "name": "Renamed Bank"}, {"id": "local"}):
        install = Install({"first@x": ("admin-pw", "admin")})
        roles_file(tmp_path, monkeypatch, {})
        north_roster(tmp_path, monkeypatch)
        roster = json.loads((tmp_path / "roster.json").read_text())
        roster["tenant"] = tenant
        (tmp_path / "roster.json").write_text(json.dumps(roster))
        capsys.readouterr()

        try:
            failed: int | None = role_accounts.seed(install.origin, admin_env, generate=True)
        except SystemExit:
            failed = None

        out = capsys.readouterr().out
        said = f"tenant {tenant.get('name')!r}"
        assert set(install.team_posts) <= {"Roles team 2"}, f"{said}: the seed made {install.team_posts}"
        assert {email for email, _ in install.invited}.isdisjoint({p["email"] for p in roster["people"]}), said
        assert failed is None or (failed >= 1 and "FAIL" in out), f"{said}: the seed refused nothing and said nothing"

    # The repo's roster: the bank's own people are never seeded, and the other three organisations' fifteen are.
    monkeypatch.delenv("OPS_ROSTER_FILE")
    real = json.loads((ROOT / "services" / "platform-service" / "seed" / "people.json").read_text())
    own = next(o for o in real["organisations"] if o["name"] == real["tenant"]["name"])
    bank = {p["id"] for p in real["people"] if set(p["teams"]) <= set(own["teams"])}
    seeded = {p.id for p in role_accounts.roster_people()}
    assert bank and seeded.isdisjoint(bank)
    assert len(seeded) == 15


def test_a_seed_before_a_staging_walk_leaves_the_roster_alone_unless_the_roles_file_opts_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # `make seed-roles ENV=staging` runs `seed --generate` before every staging screen walk, so a roster seed on that
    # path would make organisation teams and invite people each time anyone walks a screen. Like team 3's typed id, a
    # line in the roles file (STG_ROSTER=1) is what opts the roster in.
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")
    for opted_in in (False, True):
        install = Install({"first@x": ("admin-pw", "admin")})
        roles_file(tmp_path, monkeypatch, {})
        north = north_roster(tmp_path, monkeypatch, opt_in=opted_in)
        north_emails = {p["email"] for p in north}
        capsys.readouterr()

        failed = role_accounts.seed(install.origin, admin_env, generate=True)

        said = f"STG_ROSTER {'set' if opted_in else 'absent'}"
        org_teams = [name for name in install.team_posts if " - " in name]
        seeded = north_emails & {email for email, _ in install.invited}
        if opted_in:
            assert failed == 0 and len(org_teams) == 2 and seeded == north_emails, (said, org_teams, failed)
        else:
            assert failed == 0, f"{said}: the seed failed {failed}"
            assert not org_teams and not seeded, f"{said}: the seed made {org_teams} and invited {len(seeded)} people"
            assert "STG_PERSON_" not in (tmp_path / "staging-roles.env").read_text(), said


def test_a_roster_person_whose_stored_password_the_install_refuses_is_tried_once_and_told_to_reset_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A stored password that no longer signs in is fixed in the console; seed-roles cannot change it (it never resets a
    # password), so naming it as the fix sends the person in a circle. Each wrong try counts toward locking the address.
    install = Install({"first@x": ("admin-pw", "admin")})
    roles_file(tmp_path, monkeypatch, {})
    ada = north_roster(tmp_path, monkeypatch)[0]
    with (tmp_path / "staging-roles.env").open("a") as f:
        f.write(f"STG_PERSON_NORTH_ADMIN_EMAIL={ada['email']}\nSTG_PERSON_NORTH_ADMIN_PASSWORD=stale-pw\n")
    capsys.readouterr()

    role_accounts.check(install.origin, dev=False)

    out = capsys.readouterr().out
    line = next((s for s in out.splitlines() if s.startswith("FAIL person usr_north_admin")), "")
    assert install.sign_ins.count(ada["email"]) == 1, install.sign_ins
    assert "console" in line and "Settings, People" in line and "make seed-roles" not in line, line or out


def person_lines(values: dict[str, str], person: dict[str, Any]) -> tuple[str | None, str | None]:
    """The roster person's address and password lines in a roles file's values."""
    key = person["id"].removeprefix("usr_").upper()
    return values.get(f"STG_PERSON_{key}_EMAIL"), values.get(f"STG_PERSON_{key}_PASSWORD")


def test_a_seed_that_stops_part_way_has_written_the_lines_of_every_person_whose_account_it_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An account's password is set when its invitation is accepted and is shown nowhere else, so a person the seed made
    # before it stopped has no way back in unless their lines are on disk already. The run stops in two ways: Bo's
    # second team refuses after his account was made in the first, and Di's call gets no answer (a crash).
    install = Install({"first@x": ("admin-pw", "admin")})
    roles_file(tmp_path, monkeypatch, {})
    ada, bo, cy, di, _ = north_roster(tmp_path, monkeypatch)
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")
    path = tmp_path / "staging-roles.env"
    install.refuse = {(bo["email"], "North Valley Clinics - Billing")}
    install.drop = {di["email"]}

    with contextlib.suppress(Exception):
        role_accounts.seed(install.origin, admin_env, generate=True)

    set_by_accept = dict(install.accepted)
    assert di["email"] not in set_by_accept, "Di's invitation went through, so the seed did not stop there"
    values = role_accounts.read_env(path)
    for person in (ada, bo, cy):
        on_disk = person_lines(values, person) == (person["email"], set_by_accept[person["email"]])
        assert on_disk, f"{person['id']} has an account on the install and no lines, or other ones, in the roles file"
    assert path.stat().st_mode & 0o777 == 0o600

    # A rerun makes none of them again, and the password each account has is still the one the file holds.
    install.drop.clear()
    install.refuse.clear()
    before = len(install.invited)

    role_accounts.seed(install.origin, admin_env, generate=True)

    assert {email for email, _ in install.invited[before:]}.isdisjoint({ada["email"], cy["email"]})
    for person in (ada, bo, cy):
        held = {pw for email, pw in install.accepted if email == person["email"]}
        assert held == {person_lines(values, person)[1]}, f"{person['id']} was given another password on the rerun"


@pytest.mark.parametrize("held", ["admin", "viewer"], ids=["roster's role", "another role"])
def test_a_generated_password_for_an_account_already_in_the_team_is_never_written_and_the_person_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], held: str
) -> None:
    # An active member's account has a password the seed did not set: ensure_members leaves it as it is, whether it
    # answers FOUND (the roster's role) or changes the role to the roster's ("MADE member ... role viewer -> admin").
    # The password the seed generated would be written for an account that does not accept it, and the next sign-in
    # 401s.
    install = Install({"first@x": ("admin-pw", "admin")})
    roles_file(tmp_path, monkeypatch, {})
    ada = north_roster(tmp_path, monkeypatch)[0]
    install.teams = [{"id": "team_before", "name": "North Valley Clinics - Patient Services", "status": "active"}]
    install.members = [
        {"id": ada["email"], "email": ada["email"], "role": held, "status": "active", "team": "team_before"}
    ]
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")

    failed = role_accounts.seed(install.origin, admin_env, generate=True)

    out = capsys.readouterr().out
    line = next((s for s in out.splitlines() if s.startswith("FAIL person usr_north_admin")), "")
    assert "reset" in line and "console" in line, out
    assert failed == 1, out
    values = role_accounts.read_env(tmp_path / "staging-roles.env")
    assert person_lines(values, ada) == (None, None)
    # The others are made as ever: the refusal is for the one account whose password nobody here knows.
    assert person_lines(values, {"id": "usr_north_builder"})[1], values.keys()


def test_staging_calls_verify_with_certifi_unless_ssl_cert_file_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    ctx = role_accounts.tls_context()
    assert ctx is not None and ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/cert.pem")
    assert role_accounts.tls_context() is None


def test_a_seed_with_no_team_one_id_makes_the_team_by_name_when_generating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # After a staging database reset the id typed into the file belongs to the dropped database; the reset clears it.
    install = Install({"first@x": ("admin-pw", "admin")})
    (tmp_path / "staging-roles.env").write_text("")
    monkeypatch.setenv("OPS_STAGING_CONFIG", str(tmp_path))
    monkeypatch.delenv("STG_ROLES_TEAM", raising=False)
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")

    assert role_accounts.seed(install.origin, admin_env, generate=True) == 0

    values = role_accounts.read_env(tmp_path / "staging-roles.env")
    assert install.team_posts[0] == "Roles team 1"
    assert values["STG_ROLES_TEAM"] == install.teams[0]["id"]
    assert sorted(m["role"] for m in install.members if m["team"] == values["STG_ROLES_TEAM"]) == sorted(
        role_accounts.ROLES
    )


def test_a_team_the_seed_makes_is_invited_into_with_a_token_issued_after_it_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Roles team 2 is made by the run that seeds it. A token names its teams when it is issued, so the session that
    # signed in before the team existed gets team_forbidden on every invitation (seen on staging after a reset).
    install = Install({"first@x": ("admin-pw", "admin")})
    roles_file(tmp_path, monkeypatch, {})
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")

    assert role_accounts.seed(install.origin, admin_env, generate=True) == 0

    second = role_accounts.read_env(tmp_path / "staging-roles.env")["STG_ROLES_TEAM_2"]
    assert sorted(m["role"] for m in install.members if m["team"] == second) == sorted(role_accounts.ROLES)


class ForgetfulInstall:
    """A platform-service after a database reset: it signs the first admin in, and answers every call that names a
    team with the real 403 team_forbidden envelope (`{"error": {"code": ...}}`, ops_identity/resolve.py), because the
    team ids in the roles file belong to the database that was dropped."""

    def __init__(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def reply(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                self.reply(200, {"data": {"token": "t"}})

            def do_GET(self) -> None:
                self.reply(403, {"error": {"code": "team_forbidden", "message": "not a member of this team"}})

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"


def test_a_team_forbidden_refusal_names_the_stale_team_id_not_a_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The 12-08 staging reset: STAGING_ROLES_ENV kept the dropped database's team ids, every invitation answered 403
    # team_forbidden, and the log told the owner to reset a password that was never the problem.
    install = ForgetfulInstall()
    (tmp_path / "staging-roles.env").write_text("STG_ROLES_TEAM=team_old_a\nSTG_ROLES_TEAM_2=team_old_b\n")
    monkeypatch.setenv("OPS_STAGING_CONFIG", str(tmp_path))
    monkeypatch.delenv("STG_ROLES_TEAM", raising=False)
    monkeypatch.delenv("STG_ROLES_TEAM_2", raising=False)
    admin_env = tmp_path / "admin.env"
    admin_env.write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=first@x\nOPS_BOOTSTRAP_ADMIN_PASSWORD=admin-pw\n")

    failed = role_accounts.seed(install.origin, admin_env, generate=True)
    install.server.shutdown()

    out = capsys.readouterr().out
    assert failed != 0
    assert "team_old_a" in out and "team_old_b" in out, out
    assert "STG_ROLES_TEAM" in out, out
    assert "another password" not in out, out
