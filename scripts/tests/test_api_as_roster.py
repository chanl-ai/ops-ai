"""`make api AS=<org>/<role>` and the roster in services/platform-service/seed/people.json, by failure mode: a roster
name that matches two people or nobody must refuse in one line that names what the caller can use instead, and sign
nobody in; a roster that cannot be addressed (a team no organisation owns, a home team with two holders of a role, two
people sharing an address or a staging key, a password in the file) makes `AS=` refuse or pick the wrong person.
The platform is stubbed at the httpx edge; the real one is walked by the use case in docs/usecases."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
ROSTER = ROOT / "services" / "platform-service" / "seed" / "people.json"
ROLES = ("admin", "builder", "approver", "viewer", "chat_user")


def fixture_people() -> list[dict[str, Any]]:
    """North has two admins in its home team; Cy holds a role (chat_user) no dev role names; Atlas is a second
    organisation. Names, addresses and ids are chosen so no token a refusal must print also appears in HEAD's line."""

    def person(pid: str, name: str, mail: str, team: str, role: str) -> dict[str, Any]:
        return {"id": pid, "name": name, "email": mail, "teams": {team: role}}

    return [
        person("usr_north_admin", "Ada Okoro", "a.okoro@clinic.example", "team_pat", "admin"),
        person("usr_north_admin_two", "Bo Lindqvist", "b.lindqvist@clinic.example", "team_pat", "admin"),
        person("usr_north_chat_user", "Cy Dahl", "c.dahl@clinic.example", "team_pat", "chat_user"),
        person("usr_atlas_admin", "Di Fernandes", "d.fernandes@freight.example", "team_care", "admin"),
    ]


def write_roster(tmp: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    people = fixture_people()
    roster = {
        "tenant": {"id": "local", "name": "Fixture", "allowedDomains": []},
        "owner": "usr_north_admin",
        "organisations": [
            {"key": "north", "name": "North Valley Clinics", "industry": "Healthcare", "teams": ["team_pat"]},
            {"key": "atlas", "name": "Atlas Freight", "industry": "Logistics", "teams": ["team_care"]},
        ],
        "teams": [
            {"id": "team_pat", "name": "Patient Services", "ownerGroups": [], "scope": "all"},
            {"id": "team_care", "name": "Customer Care", "ownerGroups": [], "scope": "all"},
        ],
        "people": people,
    }
    (tmp / "roster.json").write_text(json.dumps(roster))
    # OPS_ROSTER_FILE points scripts/api_as.py and deploy/fly/role_accounts.py at another people.json.
    monkeypatch.setenv("OPS_ROSTER_FILE", str(tmp / "roster.json"))
    return people


def test_a_roster_name_with_two_holders_or_none_is_refused_in_one_line_and_signs_nobody_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import api_as  # noqa: PLC0415

    ada, bo, cy, di = write_roster(tmp_path, monkeypatch)
    sent: list[str] = []

    def stub(method: str, url: str, **_: Any) -> httpx.Response:
        sent.append(f"{method} {url}")
        return httpx.Response(401, json={}, request=httpx.Request(method, url))

    monkeypatch.setattr(api_as.httpx, "post", lambda url, **kw: stub("POST", url, **kw))
    monkeypatch.setattr(api_as.httpx, "request", stub)
    monkeypatch.setattr(api_as, "CACHE", tmp_path / "tokens")

    def refused(who: str) -> str:
        capsys.readouterr()
        assert api_as.main(["api", "GET", "/v1/me", "--as", who, "--service", "platform"]) == 2
        said = capsys.readouterr()
        assert said.out == "" and len(said.err.strip().splitlines()) == 1, said
        assert said.err.startswith(f"api: AS={who}"), said.err
        return said.err

    def names(line: str, person: dict[str, Any]) -> bool:
        return person["email"] in line or person["name"] in line

    # FM1, two holders: the line names the two admins of North's home team and nobody else; HEAD's line lists everyone.
    line = refused("north/admin")
    assert names(line, ada) and names(line, bo), line
    assert not names(line, cy) and not names(line, di), line
    # FM1, no such organisation: the line names the organisations there are.
    line = refused("nowhere/admin")
    assert "north" in line and "atlas" in line, line
    # FM1, no such role: the line names the roles the organisation's home team holds; chat_user is no dev role's name.
    line = refused("north/janitor")
    assert "chat_user" in line, line

    assert sent == [] and not (tmp_path / "tokens").exists()


def field_names(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield str(key)
            yield from field_names(value)
    elif isinstance(node, list):
        for item in node:
            yield from field_names(item)


def test_the_roster_gives_each_added_organisation_one_person_per_role_in_its_home_team_and_holds_no_password() -> None:
    roster = json.loads(ROSTER.read_text())
    orgs = roster.get("organisations") or []
    assert {o["key"] for o in orgs} >= {"harbor", "north", "meridian", "atlas"}, "people.json lists no organisations"

    team_ids = {t["id"] for t in roster["teams"]}
    owner: dict[str, str] = {}
    for org in orgs:
        assert org["name"] and org["industry"] and org["teams"], f"{org['key']} lacks a name, industry or teams"
        for team in org["teams"]:
            assert team in team_ids, f"{org['key']} lists {team}, which is not in teams"
            assert team not in owner, f"{team} belongs to {owner[team]} and {org['key']}"
            owner[team] = org["key"]

    people = roster["people"]
    for p in people:
        owners = {owner.get(team) for team in p["teams"]}
        assert len(owners) == 1 and None not in owners, f"{p['id']} is in teams of {sorted(map(str, owners))}"

    emails = [p["email"].lower() for p in people]
    assert len(set(emails)) == len(emails), "two people share an email"
    # A staging account's lines are STG_PERSON_<id without usr_>_EMAIL/_PASSWORD: two people with one key share lines.
    keys = [re.sub(r"[^A-Z0-9]", "_", p["id"].removeprefix("usr_").upper()) for p in people]
    assert len(set(keys)) == len(keys), "two people share a staging key"

    # The first organisation is the install's own bank: its people sign in by role name and are the role accounts on
    # staging (role_accounts.roster_people skips them), and its home team keeps two builders, so `AS=harbor/builder`
    # is refused naming both. Every organisation after it is addressed by <org>/<role>, so one person holds each role.
    assert orgs[0]["key"] == "harbor", "the first organisation is the install's own bank"
    for org in orgs[1:]:
        home = org["teams"][0]
        held = sorted(p["teams"][home] for p in people if home in p["teams"])
        assert held == sorted(ROLES), f"{org['key']}'s home team {home} holds {held}, not one person per role"

    assert not [f for f in field_names(roster) if re.search(r"pass(word|wd)|secret", f, re.IGNORECASE)]
