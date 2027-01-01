"""Installs the sample team on an Ops AI install through its public HTTP API only (from the demo seed).

    make sample-team                          the local stack, signed in as the first admin in .run/dev-admin.env
    uv run python scripts/sample_team.py install [--name NAME] [--origin URL] [--admin-env FILE]

Everything installed is listed in one manifest, scripts/sample-team/sample-team.json: the team, its people, the
templates it installs, its knowledge, the fakes (the model alias, the bank key and the egress entries), skills,
guardrails, agents, code modules, document types, the mailbox and the workflows, in that order. Workflow definitions and
function code are files in scripts/sample-team/ that the manifest names by path.

`--origin` is the install's public address: one that serves `/api/<service>/` (deploy/fly/Caddyfile) is used as it is;
a local console origin reaches each service on its own port (OPS_<SERVICE>_PORT). `--admin-env` names a file of
KEY=value lines with a workspace admin's email and password (OPS_BOOTSTRAP_ADMIN_* or OPS_DEMO_ADMIN_*); the people's
password (OPS_DEMO_PASSWORD) is generated into it on the first run and never printed.

`--manifest` installs a first team instead (scripts/sample-team/teams/<team>.json, `make sample-teams`): its team,
people and knowledge; the work its people ask about lives in the apps the team turns on, never in this manifest. Only
`team` and `people` are required there; each other section is installed when present. Its people sign in with the dev
seed's password on a local stack, so `make chat AS=<their email>` acts as them.

Each record is looked up by name or key before it is made, so a second run finds everything and makes nothing. Every
line says MADE, FOUND, FIXED, SKIP or FAIL, and the exit status is the number of FAIL lines. `--name` installs a second
team in the same workspace, with its workflow and document type ids prefixed, since each of those ids belongs to the
first team that makes it.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx
from demo_model import SAMPLE_FAKE, STACK_OWN, install_connection, model_settings, pointed_elsewhere, shared_address
from dev_egress import HOSTS, host_ip, private_address
from own_upload import own_upload_url

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SAMPLE = HERE / "sample-team"
MANIFEST = SAMPLE / "sample-team.json"
WORKFLOWS = SAMPLE / "workflows"
CODE = SAMPLE / "code"
# The manifest's sections, in install order; a section not listed here is refused, so a typo never installs nothing.
SECTIONS = (
    "team",
    "people",
    "templates",
    "knowledge",
    "fakes",
    "skills",
    "guardrails",
    "agents",
    "codeModules",
    "documentTypes",
    "mailbox",
    "workflows",
)
# A first team's manifest needs only these; the full sample team needs every section.
FIRST_TEAM = ("team", "people")
FULL_TEAM = SECTIONS
TEAMS = SAMPLE / "teams"
SERVICES = ("platform", "agents", "tools", "kb", "files", "documents")
# The team that decides tool module publish reviews: a workspace's own security team.
SECURITY_TEAM = os.environ.get("OPS_DEMO_SECURITY_TEAM", "team_security")
LOCAL_PORTS = {"platform": 8710, "agents": 8700, "tools": 8720, "kb": 8740, "files": 8750, "documents": 8760}
WAIT_S = 120.0

FAILED: list[str] = []
# What this run made or repaired; empty after a run that found everything.
CHANGED: list[str] = []


# `--expect-found`: a run after an install makes nothing, so a MADE line there is a failure.
EXPECT_FOUND: list[bool] = []


def say(state: str, what: str, detail: str = "") -> None:
    if state in ("MADE", "FIXED"):
        CHANGED.append(what)
    if state in ("MADE", "FIXED") and EXPECT_FOUND:
        state, detail = "FAIL", f"{state.lower()} on a run that expected to find everything; {detail}"
    if state == "FAIL":
        FAILED.append(what)
    print(f"{state:<6} {what}{f': {detail}' if detail else ''}", flush=True)


class Refused(Exception):
    def __init__(self, r: httpx.Response) -> None:
        super().__init__(f"{r.request.method} {r.request.url.path} answered {r.status_code}: {r.text[:400]}")
        self.status = r.status_code
        try:
            self.code = str((r.json().get("error") or {}).get("code") or "")
        except ValueError:
            self.code = ""


def data(r: httpx.Response) -> Any:
    if r.status_code >= 400:
        raise Refused(r)
    if not r.content:
        return None
    body = r.json()
    return body.get("data") if isinstance(body, dict) and "data" in body else body


def synced(kb: httpx.Client, source_id: Any) -> Any:
    """The source's sync run once it has ended: the route answers 200 with it, or 202 `queued` while it still runs."""
    run = data(kb.post(f"/v1/sources/{source_id}/sync"))
    while run["status"] in ("queued", "running"):
        time.sleep(1)
        run = data(kb.get(f"/v1/sync-runs/{run['id']}"))
    return run


def save_agent(api: httpx.Client, agent_id: Any, fields: dict[str, Any]) -> httpx.Response:
    """Save spec keys on an agent: its spec is read, each key of `fields` replaces its part, and the document goes back
    by PUT naming the copy it read (baseVersion, baseDigest) as the API requires; returns the PUT."""
    path = f"/v1/agents/{agent_id}/spec"
    seen = api.get(path)
    view = (seen.json().get("data") or {}) if seen.status_code == 200 else {}
    spec = {k: v for k, v in fields.items() if k != "note"}
    body = {
        "spec": {**(view.get("spec") or {}), **spec},
        "baseVersion": view.get("version"),
        "baseDigest": view.get("digest"),
    }
    if "note" in fields:
        body["note"] = fields["note"]
    return api.put(path, json=body)


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def service_urls(origin: str) -> dict[str, str]:
    """`/api/<service>` on an origin that routes them, else each service on its local port."""
    origin = origin.rstrip("/")
    try:
        routed = httpx.get(f"{origin}/api/platform/v1/health", timeout=10).status_code == 200
    except httpx.HTTPError:
        routed = False
    if routed:
        return {s: f"{origin}/api/{s}" for s in SERVICES}
    host = httpx.URL(origin).host
    if host not in {"localhost", "127.0.0.1"}:
        raise SystemExit(f"seed: {origin} serves no /api/platform/v1/health and is not a local console")
    return {s: f"http://127.0.0.1:{os.environ.get(f'OPS_{s.upper()}_PORT', LOCAL_PORTS[s])}" for s in SERVICES}


@dataclass
class Session:
    """One signed-in person: a client per service, acting in `team` (X-Team-Id) once it is set."""

    urls: dict[str, str]
    token: str
    email: str
    team: str | None = None
    # Kept for a step-up, which asks the person for their password again.
    password: str = field(default="", repr=False)
    name: str = ""
    clients: dict[str, httpx.Client] = field(default_factory=dict)

    def __call__(self, service: str) -> httpx.Client:
        if service not in self.clients:
            self.clients[service] = httpx.Client(base_url=self.urls[service], timeout=90)
        client = self.clients[service]
        client.headers["Authorization"] = f"Bearer {self.token}"
        if self.team:
            client.headers["X-Team-Id"] = self.team
        else:
            client.headers.pop("X-Team-Id", None)
        return client


def sign_in(urls: dict[str, str], email: str, password: str, team: str | None = None) -> Session:
    r = httpx.post(f"{urls['platform']}/v1/auth/sign-in", json={"email": email, "password": password}, timeout=30)
    return Session(urls, str(data(r)["token"]), email, team, password)


def settled(person: Session) -> Session:
    """The person signed in again until their token outlives the role and permission writes the install just made: a
    token issued before the last of them is refused as `permissions_changed` on a new database."""
    for _ in range(int(WAIT_S / 1.5)):
        r = person("kb").get("/v1/knowledge-bases", params={"pageSize": 1})
        if r.status_code != 401 or "permissions_changed" not in r.text:
            return person
        time.sleep(1.5)
        person.token = sign_in(person.urls, person.email, person.password, person.team).token
    return person


def until(probe: Any, seconds: float = WAIT_S, every: float = 1.5) -> Any:
    """`probe()` until it returns something truthy, or None after `seconds`."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = probe()
        if found:
            return found
        time.sleep(every)
    return None


def items(page: Any) -> list[dict[str, Any]]:
    """The rows of a list answer, whichever envelope the route uses."""
    if isinstance(page, list):
        return page
    if isinstance(page, dict):
        for key in ("data", "items", "rows", "results"):
            if isinstance(page.get(key), list):
                return page[key]
    return []


def every_row(api: httpx.Client, path: str) -> list[dict[str, Any]]:
    """Every row of a list on the shared contract, one page at a time until `pagination.hasNext` is false."""
    out: list[dict[str, Any]] = []
    for n in range(1, 1000):
        page = data(api.get(path, params={"page": n, "pageSize": 50}))
        out.extend(items(page))
        body = cast(dict[str, Any], page) if isinstance(page, dict) else {}
        meta = cast(dict[str, Any], body.get("pagination") or {})
        if not meta.get("hasNext"):
            break
    return out


# ── Team and people ──────────────────────────────────────────────────────────────────────────────────────────────


def ensure_team(admin: Session, spec: dict[str, Any]) -> str:
    found = items(data(admin("platform").get("/v1/settings/teams", params={"search": spec["name"]})))
    team = next((t for t in found if t["name"].lower() == spec["name"].lower()), None)
    if team:
        if team["status"] != "active":
            data(admin("platform").post(f"/v1/settings/teams/{team['id']}/restore"))
            say("MADE", f"team {spec['name']}", "restored from archived")
        else:
            say("FOUND", f"team {spec['name']}", team["id"])
        return str(team["id"])
    made = data(admin("platform").post("/v1/settings/teams", json={"name": spec["name"], "admin": admin.email}))
    say("MADE", f"team {spec['name']}", made["id"])
    return str(made["id"])


def ensure_people(admin: Session, team: str, people: list[dict[str, Any]], password: str) -> dict[str, Session]:
    """Each person by invitation, as a bank adds one: the admin invites, the person accepts with a name and password."""
    on_team = Session(admin.urls, admin.token, admin.email, team)
    members = {m["email"].lower(): m for m in every_row(on_team("platform"), "/v1/settings/members")}
    sessions: dict[str, Session] = {}
    for person in people:
        email = person["email"].lower()
        member = members.get(email)
        if member and member["status"] == "active":
            say("FOUND", f"person {person['name']}", f"{member['role']} in the team")
        else:
            if member:  # an earlier run's invitation that was never accepted
                data(on_team("platform").post("/v1/settings/members/delete", json={"ids": [member["id"]]}))
            invited = data(
                on_team("platform").post(
                    "/v1/settings/members/invite", json={"emails": [email], "role": person["role"]}
                )
            )
            token = (invited.get("invites") or [{}])[0].get("token")
            if not token:
                say("FAIL", f"person {person['name']}", f"no invitation made: {json.dumps(invited)[:300]}")
                continue
            accept_invite(admin.urls, token, email, person["name"], password)
            say("MADE", f"person {person['name']}", f"{person['role']}, {email}")
        sessions[person["key"]] = sign_in(admin.urls, email, password, team)
        sessions[person["key"]].name = person["name"]
    return sessions


def name_from(email: str) -> str:
    """A person's name read from their address: `noor.haddad@bank.test` is Noor Haddad. Chat greets a person by the
    first word of their stored name, so the bare address part would be shown whole."""
    return " ".join(w.capitalize() for w in re.split(r"[._-]+", email.split("@", 1)[0]) if w)


def accept_invite(urls: dict[str, str], token: str, email: str, name: str, password: str) -> None:
    """Accepts an invitation: a new person with a name and password; a person who already has an account (a member of
    another team) signs in first and accepts with their own session, as platform-service requires."""
    r = httpx.post(
        f"{urls['platform']}/v1/invites/{token}/accept", json={"name": name, "password": password}, timeout=30
    )
    try:
        data(r)
    except Refused as refused:
        if refused.code != "sign_in_as_invitee":
            raise
        own = sign_in(urls, email, password)
        r = httpx.post(
            f"{urls['platform']}/v1/invites/{token}/accept",
            json={"name": name},
            headers={"Authorization": f"Bearer {own.token}"},
            timeout=30,
        )
        data(r)


def ensure_members(admin: Session, team: str, members: list[tuple[str, str]], password: str) -> None:
    """`--member email:role`: people outside team.json (the logins a person demonstrates with) join the team with their
    role, each accepting the invitation as themselves; one already active in it is left as it is."""
    on_team = Session(admin.urls, admin.token, admin.email, team)
    # Every page: a team with more members than one page holds would get a second invitation for a person on page two.
    known = {m["email"].lower(): m for m in every_row(on_team("platform"), "/v1/settings/members")}
    for email, role in members:
        member = known.get(email.lower())
        if member and member["status"] == "active":
            if member["role"] != role:
                data(on_team("platform").post("/v1/settings/members/role", json={"ids": [member["id"]], "role": role}))
                say("MADE", f"member {email}", f"role {member['role']} -> {role}")
            else:
                say("FOUND", f"member {email}", role)
            continue
        if member:  # an invitation never accepted, perhaps with another role
            data(on_team("platform").post("/v1/settings/members/delete", json={"ids": [member["id"]]}))
        invited = data(on_team("platform").post("/v1/settings/members/invite", json={"emails": [email], "role": role}))
        token = (invited.get("invites") or [{}])[0].get("token")
        if not token:
            say("FAIL", f"member {email}", f"no invitation made: {json.dumps(invited)[:300]}")
            continue
        accept_invite(admin.urls, token, email, name_from(email), password)
        say("MADE", f"member {email}", role)


ADMIN: list[Session] = []


def approving_team(r: httpx.Response) -> str | None:
    """The team a 403 says approves this step, when the caller is not in it."""
    if r.status_code != 403:
        return None
    error = (r.json().get("error") or {}) if r.content else {}
    return (
        str((error.get("details") or {}).get("teamId") or "") or None if error.get("code") == "role_required" else None
    )


def join_team(admin: Session, person: Session, team_id: str, role: str) -> None:
    """`person` joins `team_id` with `role` by invitation, accepted with their own session; their token is renewed so
    it carries the team."""
    there = sign_in(admin.urls, admin.email, admin.password, team_id)
    members = {m["email"].lower(): m for m in every_row(there("platform"), "/v1/settings/members")}
    if (members.get(person.email) or {}).get("status") != "active":
        invited = data(
            there("platform").post("/v1/settings/members/invite", json={"emails": [person.email], "role": role})
        )
        token = (invited.get("invites") or [{}])[0].get("token")
        accepted = httpx.post(
            f"{admin.urls['platform']}/v1/invites/{token}/accept",
            json={"name": person.name or name_from(person.email)},
            headers={"Authorization": f"Bearer {person.token}"},
            timeout=30,
        )
        data(accepted)
        say("MADE", f"person {person.email} in {team_id}", role)
    person.token = sign_in(person.urls, person.email, person.password, person.team).token


# ── Files and knowledge ──────────────────────────────────────────────────────────────────────────────────────────


def upload(who: Session, name: str, body: bytes, mime: str, purpose: str) -> str:
    """The console's upload: a ticket, the bytes, then complete. Files-service dedupes on the digest, so the same
    bytes uploaded again answer the file already stored."""
    meta = {
        "name": name,
        "size": len(body),
        "mime": mime,
        "purpose": purpose,
        "digest": hashlib.sha256(body).hexdigest(),
    }
    files = who("files")
    ticket = data(
        files.post("/v1/files/uploads", json=meta, headers={"Idempotency-Key": f"demo-{meta['digest'][:32]}"})
    )
    if ticket.get("uploadUrl"):
        # The local storage backend's ticket is files-service's own content route, which wants the caller's token; a
        # signed storage URL ignores it.
        put = files.put(own_upload_url(ticket["uploadUrl"]), headers=ticket.get("headers") or {}, content=body)
        if put.status_code == 409:  # the same Idempotency-Key: an earlier run stored these bytes
            return str(ticket["fileId"])
        if put.status_code >= 400:
            raise Refused(put)
    done = data(files.post(f"/v1/files/uploads/{ticket['fileId']}/complete"))
    return str((done.get("file") or done)["id"])


DOCUMENT_MIME = {
    ".md": "text/markdown",
    ".pdf": "application/pdf",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def document_body(doc: dict[str, Any], folder: Path) -> tuple[bytes, str]:
    """A manifest document's bytes and type: its `text`, which is markdown, or its `file` beside the manifest."""
    if "text" in doc:
        return doc["text"].encode(), DOCUMENT_MIME[".md"]
    path = folder / doc["file"]
    return path.read_bytes(), DOCUMENT_MIME[path.suffix]


def ensure_knowledge(who: Session, bases: list[dict[str, Any]], folder: Path = MANIFEST.parent) -> dict[str, str]:
    kb = who("kb")
    ids: dict[str, str] = {}
    for base in bases:
        listed = items(data(kb.get("/v1/knowledge-bases", params={"search": base["name"], "pageSize": 100})))
        same = [b for b in listed if b["name"].lower() == base["name"].lower()]
        # This team's copy first; an unowned handbook with the same name is visible here and blocks a second
        # create, so the seed reuses it rather than 409.
        found = next((b for b in same if b.get("teamId") == who.team), None) or next(
            (b for b in same if not b.get("teamId")), None
        )
        if found and any(s.get("itemsContributed") for s in found.get("sources") or []):
            say("FOUND", f"knowledge base {base['name']}", found["id"])
            ids[base["key"]] = str(found["id"])
            continue
        made = found or data(
            kb.post(
                "/v1/knowledge-bases",
                json={
                    "name": base["name"],
                    "description": base["description"],
                    "color": base.get("color", "blue"),
                    "owner": who.email,
                },
            )
        )
        # A base an earlier run made but did not fill keeps the source it made, rather than gaining a second one.
        sources = [x.get("sourceId") for x in (found or {}).get("sources") or []]
        source = (
            {"id": sources[0]}
            if sources
            else data(
                kb.post(
                    "/v1/sources",
                    json={"type": "file", "name": base["source"], "kbIds": [made["id"]], "sensitivity": "internal"},
                )
            )
        )
        file_ids = [
            upload(who, doc["name"], *document_body(doc, folder), "knowledge_source") for doc in base["documents"]
        ]
        data(kb.post(f"/v1/sources/{source['id']}/files", json={"fileIds": file_ids}))
        run = synced(kb, source["id"])
        say(
            "MADE",
            f"knowledge base {base['name']}",
            f"{made['id']}, {len(file_ids)} documents, sync {json.dumps(run.get('counts'))}",
        )
        ids[base["key"]] = str(made["id"])
    return ids


# ── Agents ───────────────────────────────────────────────────────────────────────────────────────────────────────


def decide_publish(approver: Session, review: dict[str, Any], what: str) -> None:
    """A publish waits in Human Tasks for a person other than the builder; the approver approves it there."""
    if review.get("status") in {"approved", "published"} or review.get("decidedAt"):
        say("MADE", f"{what} publish", "live at once: the team's publish policy asks for no review")
        return
    decided = data(
        approver("agents").post(
            f"/v1/publish-requests/{review['id']}/decision",
            json={
                "decision": "approved",
                "reason": "Checked the instructions, tools and knowledge against the team's procedures.",
            },
        )
    )
    say("MADE", f"{what} publish", f"approved by {approver.email} ({decided.get('status')})")


@dataclass
class Models:
    """Which alias the demo agents answer on. The seed's own turns run on `scripted` (the fake model's committed rules);
    with `live` set, the agents are left on it at the end so a person's next chat gets a real model. An agent is moved
    back to `scripted` only when a run or chat is about to be made."""

    scripted: str = "default"
    live: str | None = None
    builder: Session | None = None
    approver: Session | None = None
    agents: dict[str, str] = field(default_factory=dict)

    @property
    def accepted(self) -> set[str]:
        return {self.scripted, *([self.live] if self.live else [])}

    def move(self, alias: str, why: str) -> None:
        assert self.builder and self.approver
        api = self.builder("agents")
        for agent_id in self.agents.values():
            detail = data(api.get(f"/v1/agents/{agent_id}"))
            if detail.get("model") == alias:
                continue
            patched = data(save_agent(api, agent_id, {"model": alias, "note": why}))
            review = data(
                api.post(f"/v1/agents/{agent_id}/publish-requests", json={"version": patched["version"], "note": why})
            )
            decide_publish(self.approver, review, f"agent {detail['name']} on {alias} v{patched['version']}")

    def scripted_now(self) -> None:
        self.move(self.scripted, "Scripted answers while the demo's chats and runs are made.")

    def live_now(self) -> None:
        if self.live:
            self.move(self.live, "Back on the live model for people's own chats.")


MODELS = Models()


# The bank's own document, served by the fake bank on the stack (tools-service reaches it through its egress list).
BANK_HOST = os.environ.get("OPS_DEMO_BANK_HOST", "api.bank.test")
BANK_MODULE = "northfield-core-banking"


def ensure_bank_module(
    builder: Session, admin: Session, *, host: str = BANK_HOST, reviewer: Session | None = None
) -> None:
    """The team's own copy of the bank system: its OpenAPI document imported as a module the team owns, published
    through the workspace's Security team as any module is. A team uses only modules it owns (team = workspace: sharing
    is installing a copy), so the agents and workflows that read customers and accounts need it before they are made.
    Reads come from GET; place_hold needs one approver of the team with a step-up; the levy webhook runs at once.
    `reviewer` decides Security's review, else the admin does. A draft an interrupted run left is finished, never made
    a second time."""
    api = builder("tools")
    listed = items(data(api.get("/v1/tool-modules", params={"search": BANK_MODULE, "pageSize": 50})))
    # The list is this team's: a published module of the same name another team holds is not here.
    found = next((m for m in listed if m["name"] == BANK_MODULE), None)
    if found is not None and found.get("status") == "published":
        say("FOUND", "bank module", str(found["id"]))
        return
    source = {"kind": "openapi", "specUrl": f"https://{host}/openapi.json"}
    try:
        doc = data(api.post("/v1/tool-modules/discover", json=source))
        # The discovery is stored; its operations are picked by name from its pages.
        offered = every_row(api, f"/v1/tool-modules/discoveries/{doc['id']}/operations")
        operations = [
            {"name": o["name"], "access": "read" if (o.get("method") or "GET").upper() == "GET" else "write"}
            for o in offered
        ]
        made = found or data(
            api.post(
                "/v1/tool-modules",
                json={
                    "name": BANK_MODULE,
                    "displayName": "Northfield Core Banking",
                    "system": doc["system"],
                    "type": "openapi",
                    "endpoint": doc["endpoint"],
                    "operations": operations,
                    "source": source,
                },
            )
        )
        module = data(api.get(f"/v1/tool-modules/{made['id']}"))
        # A module in review was set up before the review was asked for, and refuses every change until it is decided.
        for op in module["operations"] if module["status"] != "in_review" else []:
            if op["name"] == "place_hold":
                policy = {"approvers": 1, "approverTeam": builder.team, "requiresApproval": True, "stepUp": False}
                if any(op.get(k) != v for k, v in policy.items()):
                    data(api.patch(f"/v1/tool-modules/{made['id']}/operations/{op['id']}", json=policy))
            elif op["name"] == "notify_webhook" and op.get("requiresApproval") is not False:
                data(
                    api.patch(
                        f"/v1/tool-modules/{made['id']}/operations/{op['id']}",
                        json={"requiresApproval": False},
                    )
                )
        waiting = module_review(api, str(made["id"]), "The team's copy of the bank system.")
        security = reviewer
        if security is None:
            security_team = str(data(admin("platform").get("/v1/me"))["securityTeamId"])
            security = sign_in(admin.urls, admin.email, admin.password, security_team)
        decided = security("agents").post(
            f"/v1/publish-requests/{waiting['reviewId']}/decision",
            json={"decision": "approved", "reason": "The bank's own document, copied for the team."},
        )
        say("MADE" if decided.status_code < 300 else "FAIL", "bank module", f"{made['id']} {decided.status_code}")
    except Refused as e:
        say("FAIL", "bank module", str(e))


def module_review(api: httpx.Client, module_id: str, note: str) -> dict[str, Any]:
    """The module's version waiting for Security's review: the one an interrupted run asked for, else one asked now."""

    def waiting() -> dict[str, Any] | None:
        versions = data(api.get(f"/v1/tool-modules/{module_id}"))["versions"]
        return next((v for v in versions if v["status"] == "in_review"), None)

    found = waiting()
    if found is None:
        data(api.post(f"/v1/tool-modules/{module_id}/reviews", json={"note": note}))
        found = waiting()
    assert found is not None, f"tool module {module_id} has no version in review after one was asked for"
    return found


def ensure_agents(
    builder: Session,
    approver: Session,
    agents: list[dict[str, Any]],
    knowledge: dict[str, str],
    model: str,
    *,
    pins: dict[str, dict[str, str]] | None = None,
) -> dict[str, str]:
    """Each agent with its instructions, tools, knowledge, skills and guardrails, published. A published agent that
    differs from the manifest gets a new version, published the same way. `pins` holds the skill and guardrail ids by
    name, under "skills" and "guardrails"."""
    pins = pins or {"skills": {}, "guardrails": {}}
    api = builder("agents")
    ids: dict[str, str] = {}
    for agent in agents:
        skill_ids = sorted(pins["skills"][n] for n in agent.get("skills", []))
        wanted = {
            "role": agent["role"],
            "instructions": agent["instructions"],
            "model": model,
            "toolIds": agent["tools"],
            "collections": [knowledge[k] for k in agent["knowledge"]],
            # Memory writes a line per turn through its own model alias; the sample's turns are scripted.
            "memory": {"enabled": False},
            "guardrailPins": sorted(pins["guardrails"][n] for n in agent.get("guardrails", [])),
        }
        # For an agent whose work needs more than the defaults: how many steps and tool calls one reply may take, and
        # how hard its model thinks.
        more = {k: agent[k] for k in ("loop", "modelSettings") if k in agent}
        listed = items(data(api.get("/v1/agents", params={"search": agent["name"], "pageSize": 50})))
        found = next((a for a in listed if a["name"] == agent["name"] and a.get("teamId") == builder.team), None)
        if found:
            detail = data(api.get(f"/v1/agents/{found['id']}"))
            have = {k: detail.get(k) for k in wanted} | {
                "memory": {"enabled": bool((detail.get("memory") or {}).get("enabled"))},
                "guardrailPins": sorted(str(g["guardrailId"]) for g in detail.get("guardrailPins") or []),
            }
            stored = data(api.get(f"/v1/agents/{found['id']}/spec"))["spec"] if more else {}
            # A pin holds one version, so a skill published again since counts as not held and is attached anew.
            pinned = data(api.get(f"/v1/agents/{found['id']}/skills"))["pins"]
            held = sorted(str(x["skillId"]) for x in pinned if not x.get("upgradeAvailable"))
            # An agent the last run moved to the live alias (OPS_DEMO_LIVE_MODEL_ALIAS) is as the manifest wants it.
            if have["model"] in MODELS.accepted:
                have["model"] = model
            if (
                detail.get("publishedVersion")
                and have == wanted
                and held == skill_ids
                and all(stored.get(k) == v for k, v in more.items())
            ):
                say("FOUND", f"agent {agent['name']}", f"{found['id']} v{detail['publishedVersion']}")
                ids[agent["key"]] = str(found["id"])
                continue
        else:
            found = data(
                api.post(
                    "/v1/agents",
                    json={
                        "name": agent["name"],
                        "role": agent["role"],
                        "model": model,
                        "channels": ["chat"],
                        "instructions": agent["instructions"],
                    },
                )
            )
            held = []
            say("MADE", f"agent {agent['name']}", str(found["id"]))
        body = {k: v for k, v in wanted.items() if k != "guardrailPins"} | more
        body["guardrails"] = [{"id": g} for g in wanted["guardrailPins"]]
        note = agent.get("note", "Instructions, tools, knowledge, skills and guardrails for the team.")
        data(save_agent(api, found["id"], {**body, "note": note}))
        for sid in skill_ids:
            if sid not in held:
                data(api.put(f"/v1/agents/{found['id']}/skills/{sid}", json={}))
        version = data(api.get(f"/v1/agents/{found['id']}"))["version"]
        review = data(
            api.post(
                f"/v1/agents/{found['id']}/publish-requests",
                json={"version": version, "note": "Release for the team."},
            )
        )
        decide_publish(approver, review, f"agent {agent['name']} v{version}")
        ids[agent["key"]] = str(found["id"])
    return ids


# ── Document types ───────────────────────────────────────────────────────────────────────────────────────────────

SEEDED_DOCUMENT_TYPES = ROOT / "services" / "documents-service" / "scripts" / "seed_document_types.py"


def _create_document_type(builder: Session, module: Any, kind: dict[str, Any]) -> httpx.Response:
    body = {
        **getattr(module, kind["seed"]),
        "id": kind["id"],
        "name": kind["name"],
        "description": kind["description"],
    }
    return builder("documents").post("/v1/document-types", json=body)


def _retarget_document_type(spec: dict[str, Any], old: str, new: str) -> None:
    """Workflows that named `old` as this team's type now name `new`."""
    for wf in spec.get("workflows") or []:
        mapping = wf.get("documentTypes")
        if isinstance(mapping, dict):
            wf["documentTypes"] = {k: new if v == old else v for k, v in mapping.items()}


def ensure_document_types(builder: Session, spec: dict[str, Any]) -> None:
    """The team's own copy of a seeded document type (its fields from documents-service's seed), under its own id.
    An id another team already holds is created under this team's prefix, and the workflows that name it follow."""
    loaded = importlib.util.spec_from_file_location("seed_document_types", SEEDED_DOCUMENT_TYPES)
    assert loaded and loaded.loader
    module = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(module)
    prefix = prefix_of(str((spec.get("team") or {}).get("name") or "team"))
    for kind in spec["documentTypes"]:
        kind.setdefault("key", kind["id"])
        made = _create_document_type(builder, module, kind)
        if made.status_code == 409:
            # The id is taken in the workspace; it is this team's only if the team can read it.
            if builder("documents").get(f"/v1/document-types/{kind['id']}").status_code == 200:
                say("FOUND", f"document type {kind['name']}", kind["id"])
                continue
            old = kind["id"]
            kind["id"] = old if old.startswith(prefix) else f"{prefix}{old}"
            if kind["id"] == old:
                say("FAIL", f"document type {kind['name']}", f"{old} is another team's")
                continue
            _retarget_document_type(spec, old, kind["id"])
            made = _create_document_type(builder, module, kind)
            if made.status_code == 409:
                say("FAIL", f"document type {kind['name']}", f"{kind['id']} is another team's")
                continue
        data(made)
        fields = getattr(module, kind["seed"]).get("fields") or []
        say("MADE", f"document type {kind['name']}", f"{kind['id']} v1, {len(fields)} fields")


# ── The team mailbox ─────────────────────────────────────────────────────────────────────────────────────────────


def hostport(value: str) -> tuple[str, int]:
    host, _, port = value.rpartition(":")
    return host, int(port)


# How a failed sign-in reads when the mail server did not answer, which says nothing about the password.
UNREACHABLE = ("[Errno", "timed out", "TimeoutError", "[SSL")


def security_admin(admin: Session) -> Session:
    """The admin acting in the workspace's Security team, whose admins write every team's secrets."""
    security_team = str(data(admin("platform").get("/v1/settings/workspace-teams"))["securityTeam"])
    return sign_in(admin.urls, admin.email, admin.password, security_team)


def has_secret(security: Session, team_id: str, name: str) -> bool:
    theirs = items(data(security("tools").get(f"/v1/secrets?teamId={team_id}&search={name}")))
    return any(x["name"] == name for x in theirs)


def ensure_team_secret(admin: Session, team_id: str, name: str, value: str) -> None:
    """A Secrets-page secret in `team_id`, as a Security admin creates one (POST /v1/secrets with teamId). A name
    already there is left; its value never comes back, so it is not compared."""
    security = security_admin(admin)
    # The list answers one page, so the secret is searched for by name, never looked for on the first page.
    if has_secret(security, team_id, name):
        say("FOUND", f"secret {name}")
        return
    data(security("tools").post("/v1/secrets", json={"name": name, "value": value, "teamId": team_id}))
    say("MADE", f"secret {name}", f"for team {team_id}")


def stopped_reading(box: dict[str, Any]) -> bool:
    """Whether a live workflow watches the mailbox and its last read is older than several of the listener's passes
    (one each `email_poll_seconds`, 30)."""
    read = box.get("lastReadAt")
    if not read or not box.get("workflows") or box.get("paused"):
        return False
    return datetime.now(UTC) - datetime.fromisoformat(read) > timedelta(seconds=90)


def ensure_mailbox(
    admin: Session, lead: Session, env: dict[str, str], spec: dict[str, Any], *, password_required: bool = False
) -> str | None:
    """The team's legal orders mailbox on Channels > Email, as an admin connects one: its password a Secrets-page
    secret only the team may use (set by a Security admin), then Test connection. A mailbox on other servers than the
    ones named is moved to them, and a secret the server refuses is replaced by the password given, if one is.
    `password_required` refuses to invent a password: only the dev mail fakes take any."""
    # The manifest's hosts are the dev mail fakes; OPS_DEMO_* in the env file names another install's servers.
    address = env.get("OPS_DEMO_MAILBOX") or spec.get("address")
    if not address:
        say("SKIP", "mailbox", "no address in the manifest or OPS_DEMO_MAILBOX")
        return None
    imap_host, imap_port = hostport(env.get("OPS_DEMO_IMAP") or spec["imap"])
    smtp_host, smtp_port = hostport(env.get("OPS_DEMO_REPLY_SMTP") or spec["replySmtp"])
    tls = env["OPS_DEMO_MAIL_TLS"] != "0" if "OPS_DEMO_MAIL_TLS" in env else bool(spec.get("tls"))
    secret, team_id = spec["secret"], str(lead.team)
    password = env.get("OPS_DEMO_MAILBOX_PASSWORD")
    if password_required and not password and not has_secret(security_admin(admin), team_id, secret):
        say("FAIL", f"mailbox {address}", f"no secret {secret} yet: set OPS_DEMO_MAILBOX_PASSWORD to the password")
        return None
    # The secret is the lead's team's own; a Security admin writes and reads it by naming that team.
    ensure_team_secret(admin, team_id, secret, password or uuid.uuid4().hex)
    servers = {
        "imapHost": imap_host,
        "imapPort": imap_port,
        "imapTls": tls,
        "smtpHost": smtp_host,
        "smtpPort": smtp_port,
        "smtpStarttls": tls,
    }
    boxes = items(data(lead("agents").get("/v1/channels/mailboxes")))
    box = next((b for b in boxes if b["address"].lower() == address.lower()), None)
    if box is None:
        signs_in = {"passwordSecret": secret, "sender": "smtp", "fromAddress": address, "senderSecret": secret}
        body = {"name": spec["name"], "address": address, "provider": "imap", **servers, **signs_in}
        box = data(lead("agents").post("/v1/channels/mailboxes", json=body))
        say("MADE", f"mailbox {address}", str(box["id"]))
    elif moved := {k: v for k, v in servers.items() if box.get(k) != v}:
        data(lead("agents").patch(f"/v1/channels/mailboxes/{box['id']}", json=moved))
        say("FIXED", f"mailbox {address}", f"{box['id']}: {', '.join(moved)}")
    else:
        say("FOUND", f"mailbox {address}", str(box["id"]))
    if box.get("paused"):
        data(lead("agents").patch(f"/v1/channels/{box['id']}", json={"paused": False}))
        say("FIXED", f"mailbox {address}", "resumed")

    def tested() -> tuple[bool, str, bool]:
        """Whether the mailbox works, what the test said, and whether the server refused the password."""
        result = data(lead("agents").post(f"/v1/channels/mailboxes/{box['id']}/test"))
        ran, why = result.get("steps") or [], str(result.get("error") or "")
        steps = ", ".join(f"{x['title']}: {x['state']}" for x in ran)
        at_sign_in = any(x["title"] == "Sign in" and x["state"] == "failed" for x in ran)
        refused = at_sign_in and not any(sign in why for sign in UNREACHABLE)
        return bool(result.get("ok")), f"{steps}{f' ({why})' if why else ''}", refused

    works, steps, refused = tested()
    unread = "nothing had read it" if works and stopped_reading(box) else ""
    if refused and password:
        # The value never comes back, so a refused secret is the only sign that the server's password changed.
        body = {"value": password}
        data(security_admin(admin)("tools").post(f"/v1/secrets/{secret}/rotate?teamId={team_id}", json=body))
        works, steps, _ = tested()
        if works:
            say("FIXED", f"secret {secret}", "the mailbox refused the stored password; it takes the one given")
            unread = "refused before"
    if unread:
        # The listener leaves a mailbox that refused it alone until its record changes, however well it works again.
        data(lead("agents").patch(f"/v1/channels/mailboxes/{box['id']}", json={"name": box["name"]}))
        say("FIXED", f"mailbox {address}", f"{unread}; it is read again within a minute")
    say("FOUND" if works else "FAIL", f"mailbox {address} test", steps)
    return address if works else None


# ── Workflows ────────────────────────────────────────────────────────────────────────────────────────────────────


def placeholders(value: Any, names: dict[str, str]) -> Any:
    """`{agent:<key>}`, `{workflow:<key>}` and `{documentType:<id>}` in a definition file name a record this run made:
    an agent by its key, a workflow by its team.json key, a document type by its team.json id."""
    if isinstance(value, str):
        pattern = r"\{(agent|workflow|documentType):(\w+)\}"
        return re.sub(pattern, lambda m: names[f"{m.group(1)}:{m.group(2)}"], value)
    if isinstance(value, list):
        return [placeholders(v, names) for v in value]
    if isinstance(value, dict):
        return {k: placeholders(v, names) for k, v in value.items()}
    return value


def same_definition(stored: dict[str, Any], wanted: dict[str, Any]) -> bool:
    """Whether the stored version is the file's, read as numbers (the service stores positions as floats). A node the
    file gives no position is laid out by the service, so its stored position is not compared."""
    keys = ("name", "description", "nodes", "connections")
    unplaced = {n["id"] for n in wanted.get("nodes") or [] if "position" not in n}
    stored = stored | {
        "nodes": [
            {k: v for k, v in n.items() if not (k == "position" and n["id"] in unplaced)}
            for n in stored.get("nodes") or []
        ]
    }

    def plain(d: dict[str, Any]) -> str:
        return json.dumps(json.loads(json.dumps({k: d.get(k) for k in keys}), parse_int=float), sort_keys=True)

    return plain(stored) == plain(wanted)


SEEDED_WORKFLOWS = ROOT / "services" / "agents-service" / "seed" / "engine_workflows.json"


def definition_of(wf: dict[str, Any], names: dict[str, str], mailbox: str | None) -> dict[str, Any]:
    """The team's copy of a workflow: its own file under workflows/, or a seeded workflow (`seed`) under the team's id
    and name, with the workflows it starts renamed to the team's copies and its email trigger on the team's mailbox."""
    if "file" in wf:
        own = placeholders(json.loads((WORKFLOWS / wf["file"]).read_text()), names)
        return own | {"id": wf.get("id") or own["id"]}
    seeded = {w["id"]: w for w in json.loads(SEEDED_WORKFLOWS.read_text())}[wf["seed"]]
    copy = {k: v for k, v in seeded.items() if k != "teamId"} | {
        "id": wf["id"],
        "name": wf["name"],
        "description": wf["description"],
    }
    for node in copy["nodes"]:
        params = node["parameters"]
        if node["type"] == "ops.action.workflow" and params.get("workflow") in wf.get("workflows", {}):
            params["workflow"] = wf["workflows"][params["workflow"]]
        kind = params.get("documentType")
        if isinstance(kind, dict) and kind.get("id") in wf.get("documentTypes", {}):
            params["documentType"] = {**kind, "id": wf["documentTypes"][kind["id"]], "version": 1}
        if node["type"] == "ops.trigger.email":
            # With no mailbox the trigger reads no mail; Start run still sends it a test email.
            if mailbox:
                params["mailbox"] = mailbox
            else:
                params.pop("mailbox", None)
    return copy


def levy_story(wf: dict[str, Any]) -> bool:
    """Whether a team.json workflow belongs to the levy story: a copy of a seeded levy workflow, or a file marked
    `story: levy`, which deploy/fly/staging/mailbox_demo.py makes under the same ids for a team
    of the same name."""
    return "seed" in wf or wf.get("story") == "levy"


def ids_by_key(spec: dict[str, Any]) -> dict[str, str]:
    """The placeholder names of the team's workflows (by team.json key) and document types (by their unprefixed id),
    each to the id the team makes it under."""
    out = {f"workflow:{wf['key']}": wf["id"] for wf in spec["workflows"] if "id" in wf}
    return out | {f"documentType:{k.get('key') or k['id']}": k["id"] for k in spec["documentTypes"]}


def team_workflows(spec: dict[str, Any], *, no_levy: bool) -> list[dict[str, Any]]:
    """The workflows the seed makes: with `--no-levy` the levy story's are left to the court order demo's setup."""
    return [wf for wf in spec["workflows"] if not (no_levy and levy_story(wf))]


def ensure_workflows(
    builder: Session, approver: Session, workflows: list[dict[str, Any]], names: dict[str, str], mailbox: str | None
) -> None:
    api = builder("agents")
    for wf in workflows:
        if wf.get("needsMailbox") and not mailbox:
            say("NOTE", f"workflow {wf['name']}", "no OPS_DEMO_MAILBOX: reads no mail; Start run sends test emails")
        definition = definition_of(wf, names, mailbox)
        wid = definition["id"]
        found = api.get(f"/v1/workflows/definitions/{wid}")
        view = data(found) if found.status_code == 200 else None
        same = view is not None and same_definition(view.get("definition") or {}, definition)
        if same and view.get("stage") == "live":
            say("FOUND", f"workflow {definition['name']}", f"{wid} v{view['version']} live")
            continue
        if not same:
            view = data(api.post("/v1/workflows/definitions", json={"definition": definition}))
            say("MADE", f"workflow {definition['name']}", f"{wid} v{view.get('version')}")
        asked = api.post(
            f"/v1/workflows/definitions/{wid}/publish-requests", json={"note": "First release for the team."}
        )
        if asked.status_code == 409 and Refused(asked).code == "not_a_draft":
            # The seed's version is one the team had before; a later one someone published stays live.
            say("NOTE", f"workflow {definition['name']}", f"{wid}: a later version is live and is left as it is")
            continue
        decide_publish(approver, data(asked), f"workflow {definition['name']}")


def ensure_code_modules(builder: Session, security: Session, modules: list[dict[str, Any]]) -> None:
    """Each code tool module, its function's source read from code/ beside this script, made by the builder
    and published through Security's review as any module is. A module of that name already in the team is FOUND; when
    its function's text or description differs from the file's, the file's is published, which needs no review."""
    api = builder("tools")
    for spec in modules:
        listed = items(data(api.get("/v1/tool-modules", params={"search": spec["name"], "pageSize": 50})))
        found = next((m for m in listed if m["name"] == spec["name"]), None)
        fn = spec["function"]
        source = (CODE / fn["code"]["file"]).read_text()
        code = {k: v for k, v in fn["code"].items() if k != "file"} | {"source": source}
        if found is not None and found.get("status") == "published":
            at = f"/v1/tool-modules/{found['id']}"
            held = next(o for o in data(api.get(at))["operations"] if o["name"] == fn["name"])
            same = held["code"]["source"] == source and held["description"] == fn["description"]
            if not same:
                changed = {"description": fn["description"], "code": code}
                data(api.patch(f"{at}/operations/{held['id']}", json=changed))
                data(api.post(f"{at}/versions", json={"note": "The function in the sample files changed."}))
            say("FOUND" if same else "FIXED", f"code module {spec['displayName']}", str(found["id"]))
            continue
        body = {k: v for k, v in spec.items() if k not in ("key", "function")} | {
            "type": "code",
            "endpoint": "",
            "function": fn | {"code": code},
        }
        module = found or data(api.post("/v1/tool-modules", json=body))
        say("MADE" if found is None else "FOUND", f"code module {spec['displayName']}", str(module["id"]))
        waiting = module_review(api, str(module["id"]), "The demo team's levy rules.")
        decided = security("agents").post(
            f"/v1/publish-requests/{waiting['reviewId']}/decision",
            json={"decision": "approved", "reason": "Checked the function, its one bound read and its secret."},
        )
        say(
            "MADE" if decided.status_code < 300 else "FAIL",
            f"code module {spec['displayName']} publish",
            str(decided.status_code),
        )


def ensure_tool_access(
    admin: Session, team: str, *, owning_team: str, modules: list[str], approver: Session, why: str
) -> None:
    """`--tool-access`: each of the team's live workflows is granted the operations of each module another team owns
    (the bank system, the platform tools), as a builder asks on the module's Access tab and that team's approver
    decides in Human Tasks. The grant is what lets the team's people see those modules and its runs call them. A
    workflow no team owns is left out; one already granted, or waiting, is not asked again."""
    ours = Session(admin.urls, admin.token, admin.email, team)
    flows = [
        w
        for w in items(data(ours("agents").get("/v1/workflows/definitions", params={"pageSize": 100})))
        if w.get("status") == "live"
    ]
    owner = sign_in(admin.urls, admin.email, admin.password, owning_team)
    approver.team = owning_team
    for module_id in modules:
        module = data(owner("tools").get(f"/v1/tool-modules/{module_id}"))
        operations = [o["name"] for o in module["operations"] if o.get("enabled", True)]
        for flow in flows:
            what = f"tool access {module['displayName']} for {flow['name']} ({flow['workflowId']})"
            held = [a for a in module.get("approvals") or [] if a["workflowId"] == flow["workflowId"]]
            if any(a["status"] == "approved" for a in held):
                say("FOUND", what, "approved")
                continue
            asked = next((a for a in held if a["status"] == "requested"), None)
            if asked is None:
                body = {
                    "workflowId": flow["workflowId"],
                    "environment": "production",
                    "operations": operations,
                    "expiresInDays": 365,
                    "justification": why,
                }
                # Asked by the module's own team, which reads the module; tools-service finds the workflow in any team.
                r = owner("tools").post(f"/v1/tool-modules/{module_id}/approvals", json=body)
                if r.status_code == 422:
                    say("SKIP", what, "no team owns the workflow")
                    continue
                asked = data(r)
            key = str(asked["reviewId"])
            review = until(lambda k=key: _review_by_key(approver, k), seconds=90)
            if review is None:
                say("FAIL", what, f"no Human Task for {key} within 90 s (is the workflow worker up?)")
                continue
            decide(approver, str(review["id"]), {"decision": "approve", "reason": why})
            say("MADE", what, f"approved by {approver.email}")


def _review_by_key(who: Session, key: str) -> dict[str, Any] | None:
    """The Human Task of a service event's run, once the run has reached it."""
    r = who("agents").get(f"/reviews/by-run-key/{key}")
    return data(r) if r.status_code == 200 else None


def _holds(stored: Any, wanted: Any) -> bool:
    """Whether what a service stored says what the file does; fields only the service adds are not compared."""
    if isinstance(wanted, dict):
        return isinstance(stored, dict) and all(_holds(stored.get(k), v) for k, v in wanted.items())
    if isinstance(wanted, list):
        return isinstance(stored, list) and len(stored) == len(wanted) and all(map(_holds, stored, wanted))
    return stored == wanted


def ensure_skills(builder: Session, approver: Session, skills: list[dict[str, Any]]) -> dict[str, str]:
    """The team's skills, each published through review; found by name before it is made. A skill with steps that
    differs from the file's gets a new version, published the same way. Answers name to id, for the agents that pin
    them."""
    api = builder("agents")
    have = {s["name"]: s for s in every_row(api, "/v1/skills")}
    ids: dict[str, str] = {}
    for skill in skills:
        found = have.get(skill["name"]) or data(api.post("/v1/skills", json=skill))
        sid = ids[skill["name"]] = str(found["id"])
        detail = data(api.get(f"/v1/skills/{sid}"))
        # Only a skill with steps: a person may have edited the text of another on the page, and it is theirs to keep.
        if skill.get("steps") and not _holds(detail["content"], skill):
            base = {"baseVersion": detail["version"], "baseDigest": detail["digest"]}
            detail = data(api.put(f"/v1/skills/{sid}/draft", json=skill | base))
        if detail.get("publishedVersion") is not None and detail["publishedVersion"] == detail["version"]:
            say("FOUND", f"skill {skill['name']}", f"{sid} published")
            continue
        if not detail.get("pendingReviewId"):
            detail = data(api.post(f"/v1/skills/{sid}/publish-requests", json={"note": "For the team."}))
        # A skill's publish answers the skill; its open request is `pendingReviewId`, none when it went live at once.
        pending = detail.get("pendingReviewId")
        decide_publish(approver, {"id": pending} if pending else {"status": "published"}, f"skill {skill['name']}")
    return ids


def ensure_guardrails(builder: Session, approver: Session, rules: list[dict[str, Any]]) -> dict[str, str]:
    """The team's guardrails, each published through review; found by name before it is made. Answers name to id."""
    api = builder("agents")
    have = {g["name"]: g for g in every_row(api, "/v1/guardrails")}
    ids: dict[str, str] = {}
    for rule in rules:
        found = have.get(rule["name"]) or data(api.post("/v1/guardrails", json=rule))
        gid = ids[rule["name"]] = str(found["id"])
        if found.get("publishedVersion") is not None:
            say("FOUND", f"guardrail {rule['name']}", f"{gid} published")
            continue
        if not found.get("pendingRequestId"):
            body = {"version": found.get("version") or 1, "note": "For the team."}
            found = data(api.post(f"/v1/guardrails/{gid}/publish-requests", json=body))
        pending = found.get("pendingRequestId")
        decide_publish(approver, {"id": pending} if pending else {"status": "published"}, f"guardrail {rule['name']}")
    return ids


def ensure_default_agent(admin: Session, agents: dict[str, str], key: str | None) -> None:
    if not key or key not in agents:
        return
    found = data(admin("agents").get("/chat/default-agent"))
    if found.get("agentId") == agents[key]:
        say("FOUND", "default chat agent", agents[key])
    else:
        data(admin("agents").put("/chat/default-agent", json={"agentId": agents[key]}))
        say("MADE", "default chat agent", agents[key])


# A dispute the demo leaves at its approval step, so Overview, Human Tasks and Reviews show work a person decides.
# Jordan Whitfield is a fake bank customer (agents-service seed/datasets.json).
WAITING_DISPUTE = {
    "cardholder": "Jordan Whitfield",
    "ssnLast4": "5555",
    "merchant": "Northline Electronics",
    "amount": "482.10",
    "cardType": "credit",
    "reason": "Ordered a laptop dock on October 20; it never arrived and the merchant stopped answering.",
}


# The run list says `waiting`; one run read alone says `waiting_review`.
WAITING = {"waiting", "waiting_review"}


def ensure_waiting_dispute(lead: Session, workflow_id: str) -> None:
    """One dispute run waiting at its approval step. A run already waiting there is left; once a person decides it,
    the next install starts another, so the queue a demo opens on is never empty."""
    api = lead("agents")
    runs = items(data(api.get("/v1/runs", params={"workflowId": workflow_id})))
    waiting = next((r for r in runs if r.get("status") in WAITING), None)
    if waiting:
        say("FOUND", "dispute waiting for approval", str(waiting["id"]))
        return
    started = data(api.post("/v1/runs", json={"workflowId": workflow_id, "mode": "live", "input": WAITING_DISPUTE}))
    run = run_until(lead, str(started["runId"]), {*WAITING, "completed", "failed"})
    if run and run["status"] in WAITING:
        say("MADE", "dispute waiting for approval", str(run["id"]))
    else:
        say(
            "FAIL",
            "dispute waiting for approval",
            f"run {started['runId']} ended {run and run['status']}, not at the approval",
        )


def ensure_assistant(lead: Session) -> None:
    """The team's assistant, which agents-service makes on the team's first chat: a chat started and removed as the
    lead, so the people's first chat, or a test of the assistant, finds it there."""
    api = lead("agents")
    found = data(api.get("/v1/chat/default-agent"))
    if found.get("agentId"):
        say("FOUND", "team assistant", found["agentId"])
        return
    thread = data(api.post("/v1/chat/threads", json={"kbIds": [], "title": "[test] team assistant set-up"}))
    data(api.delete(f"/v1/chat/threads/{thread['id']}"))
    say("MADE", "team assistant", str(data(api.get("/v1/chat/default-agent")).get("agentId")))


# ── Manifest, templates and fakes ────────────────────────────────────────────────────────────────────────────────


def check_manifest(spec: dict[str, Any], required: tuple[str, ...] = FULL_TEAM, name: str = MANIFEST.name) -> None:
    """Refuses a manifest with a section this installer does not know or without one it needs."""
    given = {k for k in spec if not k.startswith("$")}
    unknown, missing = sorted(given - set(SECTIONS)), sorted(set(required) - given)
    if unknown or missing:
        raise SystemExit(f"sample-team: {name}: unknown sections {unknown}, missing sections {missing}")


TEMPLATE_READS = {"caseType": "/v1/case-types/{id}", "taskType": "/v1/task-types/{id}"}


def ensure_templates(builder: Session, templates: list[dict[str, Any]]) -> None:
    """The built-in types the team installs from templates. GET /v1/templates lists plugin copies;
    POST /v1/templates/install is not that list's write. Until a case/task install route exists, each type is one
    every team reads already, so it is checked rather than made."""
    api = builder("agents")
    for t in templates:
        what = f"template {t['kind']} {t['id']}"
        r = api.post("/v1/templates/install", json={"kind": t["kind"], "id": t["id"], "version": t["version"]})
        if r.status_code == 404:
            read = api.get(TEMPLATE_READS[t["kind"]].format(id=t["id"]))
            if read.status_code == 200:
                say("FOUND", what, "built in")
            else:
                say("FAIL", what, f"not readable ({read.status_code}) and no template install route")
            continue
        if r.status_code == 409:
            say("FOUND", what, f"v{t['version']}")
        else:
            data(r)
            say("MADE", what, f"v{t['version']}")


FAKE_PROVIDER = SAMPLE_FAKE
# Priced as a small hosted model, so the call log's cost column reads as it would for a real one.
FAKE_PRICE = {"inputPerMillion": "0.25", "outputPerMillion": "2.00"}


def local(admin: Session) -> bool:
    return httpx.URL(admin.urls["platform"]).host in {"127.0.0.1", "localhost"}


def ensure_fake_aliases(fakes: dict[str, Any], admin: Session) -> None:
    """The alias the team's agents name, served by the stack's fake model (its committed rules answer each alias by
    name), through models-service's own admin routes as the signed-in admin. The aliases the guardrail checks,
    memory and document reads use join it only when MODEL is `fake` (make sample-team passes make up's DEMO_MODEL), so
    a stack whose reads run on a real model keeps them there."""
    model = os.environ.get("MODEL") or "fake"
    port = os.environ.get("OPS_MODELS_PORT", "8730")
    fake_url = f"http://127.0.0.1:{os.environ.get('OPS_FAKE_OPENAI_PORT', '8746')}/v1"
    # As the account's admin, signed in: connections and aliases are each account's, and only its admin changes them.
    signed = {"Authorization": f"Bearer {admin.token}", **({"X-Team-Id": admin.team} if admin.team else {})}
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers=signed) as m:
        # The connections this needs, by id or by name, rather than one page of them all.
        asked = ({"ids": FAKE_PROVIDER}, {"search": FAKE_PROVIDER}, {"search": "openai-local"})
        providers = [p for q in asked for p in items(data(m.get("/v1/models/providers", params=q)))]
        found = next((p for p in providers if FAKE_PROVIDER in (p["id"], p.get("name"))), None)
        if found is None:
            body = {"name": FAKE_PROVIDER, "type": "openai-compatible", "baseUrl": fake_url}
            found = data(m.post("/v1/models/providers", json=body))
            say("MADE", f"model provider {FAKE_PROVIDER}", fake_url)
        elif found.get("baseUrl") != fake_url:
            data(m.put(f"/v1/models/providers/{found['id']}", json={"baseUrl": fake_url, "keyRef": None}))
            say("MADE", f"model provider {FAKE_PROVIDER}", f"moved to {fake_url}")
        else:
            say("FOUND", f"model provider {FAKE_PROVIDER}", fake_url)
        provider = str(found["id"])
        # The connections the dev stack itself points aliases at; any other one is an admin's choice.
        own = {provider, *(str(p["id"]) for p in providers if p.get("name") in STACK_OWN)}
        aliases = [fakes["modelAlias"]]
        if model == "fake":
            aliases += fakes.get("modelAliases", [])
        else:
            say("SKIP", "model aliases " + ", ".join(fakes.get("modelAliases", [])), f"MODEL={model}: left as they are")
        for alias in aliases:
            versions = m.get(f"/v1/models/aliases/{alias}/versions")
            wanted = {"providerId": provider, "modelId": alias, "clearedSensitivity": "restricted", **FAKE_PRICE}
            # The serving version, which the versions list (oldest first, a page at a time) may not reach. A `shared`
            # one is the install's default showing through: the account has no alias of that name of its own yet.
            current = None
            if versions.status_code != 404:
                current = items(data(m.get("/v1/models/aliases", params={"ids": alias})))[0]
            if current is not None and current.get("shared") and alias != fakes["modelAlias"]:
                where = shared_address(m)
                if pointed_elsewhere(where, install_connection(model_settings())):
                    say(
                        "SKIP",
                        f"model alias {alias}",
                        "it calls neither the fake nor the settings' server: left, may be paid",
                    )
                    continue
            if current is None or current.get("shared"):
                data(m.post("/v1/models/aliases", json={"name": alias, "kind": "chat", **wanted}))
                say("MADE", f"model alias {alias}", f"on {FAKE_PROVIDER}")
                continue
            if alias != fakes["modelAlias"] and current["providerId"] not in own:
                # An admin pointed this alias at their own model (the console's model setup): it stays there.
                say("SKIP", f"model alias {alias}", "left on the model an admin chose")
                continue
            if (current["providerId"], current["modelId"]) == (provider, alias):
                say("FOUND", f"model alias {alias}", f"v{current['version']} on {FAKE_PROVIDER}")
                continue
            wanted["clearedSensitivity"] = current["clearedSensitivity"]
            made = data(m.post(f"/v1/models/aliases/{alias}/versions", json=wanted))
            say("MADE", f"model alias {alias}", f"v{made['version']} on {FAKE_PROVIDER}")


def ensure_egress(admin: Session, fakes: dict[str, Any]) -> None:
    """The fake bank and the dev mail hosts on the workspace's egress list, with the addresses tools-service reaches
    them at: this machine's private address, or a side container's (devcontainer)."""
    security_team = str(data(admin("platform").get("/v1/settings/workspace-teams"))["securityTeam"])
    tools = sign_in(admin.urls, admin.email, admin.password, security_team)("tools")
    have = data(tools.get("/v1/egress"))
    hosts, ranges = {x["host"] for x in have["hosts"]}, {x["cidr"] for x in have["ranges"]}
    wanted = [("hosts", host, note) for host, note in HOSTS.items()]
    wanted.append(("ranges", f"{private_address()}/32", "this machine's address, for the dev mail and bank fakes"))
    for env, label in ((fakes["mail"]["greenmailEnv"], "greenmail"), (fakes["mail"]["mailpitEnv"], "mailpit")):
        if addr := host_ip(os.environ.get(env, "")):
            wanted.append(("ranges", f"{addr}/32", f"{label} side container"))
    if addr := host_ip(os.environ.get(fakes["bank"]["hostEnv"]) or fakes["bank"]["host"]):
        wanted.append(("ranges", f"{addr}/32", "fake bank side container"))
    for kind, value, note in wanted:
        if value in (hosts if kind == "hosts" else ranges):
            say("FOUND", f"egress {value}")
            continue
        data(tools.post(f"/v1/egress/{kind}", json={"value": value, "note": note}))
        say("MADE", f"egress {value}", note)


def ensure_fakes(admin: Session, lead: Session, fakes: dict[str, Any]) -> None:
    """The fake model's aliases, the fake bank's key as the team's secret and the egress entries. On a remote install
    only the secret is set: its aliases and egress list are its operators'."""
    ensure_team_secret(
        admin, str(lead.team), fakes["bank"]["secret"], os.environ.get("FAKE_BANK_KEY") or "dev-bank-key"
    )
    if not local(admin):
        say("SKIP", "model aliases and egress", "not a local stack")
        return
    ensure_fake_aliases(fakes, admin)
    ensure_egress(admin, fakes)


# ── Runs and Human Task decisions (deploy/fly/staging/mailbox_demo.py uses these) ─────────────────────────────


def run_until(who: Session, run_id: str, states: set[str]) -> dict[str, Any] | None:
    """The run once its status is one of `states`, or None after the wait."""

    def probe() -> dict[str, Any] | None:
        run = run_detail(who, run_id)
        return run if run["status"] in states else None

    return until(probe)


def decide(who: Session, review_id: str, body: dict[str, Any]) -> Any:
    """A Human Task decision; a step whose approval policy asks for a step-up gets one first, as the console's
    re-authenticate dialog does."""
    r = who("agents").post(f"/reviews/{review_id}/decision", json=body)
    owner = approving_team(r)
    if owner and owner != who.team and ADMIN:
        # The operation's writes are approved by the team that owns its tool module (team_ops locally, the Security
        # team on staging): the approver joins it with the same role, as a workspace admin would arrange.
        join_team(ADMIN[0], who, owner, "approver")
        r = who("agents").post(f"/reviews/{review_id}/decision", json=body)
    if r.status_code == 422 and Refused(r).code == "step_up_required":
        stepped = data(who("platform").post("/v1/auth/step-up", json={"password": who.password}))
        r = who("agents").post(f"/reviews/{review_id}/decision", json={**body, "stepUpToken": stepped["token"]})
    return data(r)


def run_detail(who: Session, run_id: str) -> dict[str, Any]:
    return data(who("agents").get(f"/v1/runs/{run_id}"))


def prefixed(spec: dict[str, Any], prefix: str) -> None:
    """Every workflow and document type the team makes under `prefix` + its id, with the workflows and types each
    workflow names following, so the team's copies never meet another team's ids: both kinds of id are unique in the
    workspace and belong to the first team that makes one."""
    ids: dict[str, str] = {}
    for wf in spec["workflows"]:
        own = wf.get("id") or json.loads((WORKFLOWS / wf["file"]).read_text())["id"]
        ids[own] = wf["id"] = f"{prefix}{own}"
    kinds: dict[str, str] = {}
    for kind in spec["documentTypes"]:
        kind.setdefault("key", kind["id"])
        kinds[kind["id"]] = kind["id"] = f"{prefix}{kind['id']}"
    for wf in spec["workflows"]:
        if "workflows" in wf:
            wf["workflows"] = {k: ids.get(v, v) for k, v in wf["workflows"].items()}
        if "documentTypes" in wf:
            wf["documentTypes"] = {k: kinds.get(v, v) for k, v in wf["documentTypes"].items()}


def named(spec: dict[str, Any], team: str) -> None:
    """A second team's skills, guardrails and mailbox under its own names, with its agents' pins following: a skill's
    slug, made from its name, and a mailbox address are each unique in the workspace."""
    local, _, domain = spec["mailbox"]["address"].partition("@")
    spec["mailbox"]["address"] = f"{prefix_of(team).strip('_').replace('_', '-')}-{local}@{domain}"
    for kind in ("skills", "guardrails"):
        renamed = {r["name"]: f"{team}: {r['name']}" for r in spec[kind]}
        for r in spec[kind]:
            r["name"] = renamed[r["name"]]
        for agent in spec["agents"]:
            agent[kind] = [renamed[n] for n in agent.get(kind, [])]


def team_spec(team: str) -> dict[str, Any]:
    """The manifest for a team called `team`. Its names and ids come from that name, so a team made again after its
    database was emptied has the ones it had."""
    spec = json.loads(MANIFEST.read_text())
    spec["team"]["name"] = team
    named(spec, team)
    prefixed(spec, prefix_of(team))
    return spec


def prefix_of(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") + "_"


def admin_env(path: Path) -> dict[str, str]:
    """The admin's email and password and the people's settings from `path`; the people's password is generated into
    it (mode 600) on the first run and never printed."""
    if not path.exists():
        raise SystemExit(f"sample-team: no {path}; `make up` writes the first admin there")
    env = read_env(path)
    # An install's bootstrap file (deploy/images/first_admin.sh, make up) names its first admin under OPS_BOOTSTRAP_*.
    for name in ("EMAIL", "PASSWORD"):
        env.setdefault(f"OPS_DEMO_ADMIN_{name}", env.get(f"OPS_BOOTSTRAP_ADMIN_{name}", ""))
    if not env.get("OPS_DEMO_PASSWORD"):
        env["OPS_DEMO_PASSWORD"] = f"nf-{uuid.uuid4().hex[:20]}"
        with path.open("a") as out:
            out.write(f"OPS_DEMO_PASSWORD={env['OPS_DEMO_PASSWORD']}\n")
        path.chmod(0o600)
        say("MADE", "sample people's password", f"kept in {path}")
    missing = [k for k in ("OPS_DEMO_ADMIN_EMAIL", "OPS_DEMO_ADMIN_PASSWORD") if not env.get(k)]
    if missing:
        raise SystemExit(f"sample-team: {path} has no {', '.join(missing)}")
    return env


def install_first_team(args: argparse.Namespace, env: dict[str, str]) -> int:
    """A first team (`--manifest`): the team, its people and its knowledge, and its assistant made ready."""
    path = Path(args.manifest)
    spec = json.loads(path.read_text())
    check_manifest(spec, FIRST_TEAM, path.name)
    urls = service_urls(args.origin)
    email, password = env["OPS_DEMO_ADMIN_EMAIL"], env["OPS_DEMO_ADMIN_PASSWORD"]
    admin = sign_in(urls, email, password)
    team = ensure_team(admin, spec["team"])
    admin = sign_in(urls, email, password, team)
    # The dev seed's password on a local stack, so the CLI's AS=<email> signs in as each person; elsewhere the
    # people's own generated one.
    people_password = env["OPS_DEMO_PASSWORD"]
    if local(admin):
        people_password = os.environ.get("OPS_PLATFORM_DEMO_PASSWORD") or "northfield-demo"
    made = ensure_people(admin, team, spec["people"], people_password)
    # Each invitation changes the team's permissions, so a session signed in before the last one is refused; each
    # person signs in again once all are in.
    people = {k: sign_in(urls, p.email, people_password, team) for k, p in made.items()}
    lead = people.get("lead", admin)
    builder = people.get("builder", lead)
    if spec.get("knowledge"):
        ensure_knowledge(builder, spec["knowledge"], path.parent)
    ensure_assistant(lead)
    print(f"\n{len(FAILED)} failed", flush=True)
    return len(FAILED)


def install(args: argparse.Namespace) -> int:
    env = admin_env(args.admin_env)
    if args.expect_found:
        EXPECT_FOUND.append(True)
    if args.manifest:
        return install_first_team(args, env)
    spec = json.loads(MANIFEST.read_text())
    check_manifest(spec)
    if args.name:
        spec["team"]["name"] = args.name
        named(spec, args.name)
    if args.workflow_prefix or args.name:
        prefixed(spec, args.workflow_prefix or prefix_of(args.name))
    members = [tuple(m.rsplit(":", 1)) for m in args.member]
    if members and not os.environ.get(args.member_password_env):
        raise SystemExit(f"sample-team: --member needs the members' password in {args.member_password_env}")
    urls = service_urls(args.origin)
    email, password = env["OPS_DEMO_ADMIN_EMAIL"], env["OPS_DEMO_ADMIN_PASSWORD"]
    admin = sign_in(urls, email, password)
    team = ensure_team(admin, spec["team"])
    # A token names the teams its person was in when it was issued; sign in again to act in the new team.
    admin = sign_in(urls, email, password, team)
    people = ensure_people(admin, team, spec["people"], env["OPS_DEMO_PASSWORD"])
    if members:
        ensure_members(admin, team, [(e, r) for e, r in members], os.environ[args.member_password_env])
    people["admin"] = admin
    people = {k: settled(v) for k, v in people.items()}
    admin = people["admin"]
    ADMIN.append(admin)
    lead, builder, approver = people["lead"], people["builder"], people["approver"]
    ensure_templates(builder, spec["templates"])
    knowledge = ensure_knowledge(builder, spec["knowledge"])
    model = env.get("OPS_DEMO_MODEL_ALIAS") or spec["fakes"]["modelAlias"]
    MODELS.scripted, MODELS.live = model, env.get("OPS_DEMO_LIVE_MODEL_ALIAS") or None
    MODELS.builder, MODELS.approver = builder, approver
    ensure_fakes(admin, lead, spec["fakes"])
    ensure_bank_module(builder, admin)
    pins = {
        "skills": ensure_skills(builder, approver, spec["skills"]),
        "guardrails": ensure_guardrails(builder, approver, spec["guardrails"]),
    }
    agents = ensure_agents(builder, approver, spec["agents"], knowledge, model, pins=pins)
    MODELS.agents = agents
    ensure_default_agent(admin, agents, spec["team"].get("defaultAgent"))
    if not args.no_levy:
        security = sign_in(urls, email, password, SECURITY_TEAM)
        ensure_code_modules(builder, security, spec["codeModules"])
    ensure_document_types(builder, spec)
    names = {f"agent:{k}": v for k, v in agents.items()} | ids_by_key(spec)
    mailbox = ensure_mailbox(admin, lead, env, spec["mailbox"])
    ensure_workflows(builder, approver, team_workflows(spec, no_levy=args.no_levy), names, mailbox)
    dispute = next(wf for wf in spec["workflows"] if wf["key"] == "dispute")
    MODELS.scripted_now()
    ensure_waiting_dispute(lead, dispute.get("id") or json.loads((WORKFLOWS / dispute["file"]).read_text())["id"])
    if args.tool_access:
        if not (args.tool_access_team and args.tool_approver and os.environ.get(args.tool_approver_password_env)):
            raise SystemExit("sample-team: --tool-access needs --tool-access-team, --tool-approver and its password")
        tool_approver = sign_in(urls, args.tool_approver, os.environ[args.tool_approver_password_env])
        why = "The team's workflows read customers and accounts and write holds and replies through these tools."
        ensure_tool_access(
            admin, team, owning_team=args.tool_access_team, modules=args.tool_access, approver=tool_approver, why=why
        )
    MODELS.live_now()
    print(f"\n{len(FAILED)} failed", flush=True)
    return len(FAILED)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("install", help="install the sample team; a second run finds it and makes nothing")
    console = f"http://localhost:{os.environ.get('OPS_CONSOLE_PORT', '3016')}"
    run_dir = Path(os.environ.get("OPS_RUN_DIR") or ROOT / ".run")
    cmd.add_argument("--origin", default=console, help=f"the install's public address (default {console})")
    cmd.add_argument(
        "--admin-env",
        type=Path,
        default=run_dir / "dev-admin.env",
        help="file with OPS_BOOTSTRAP_ADMIN_* (or OPS_DEMO_ADMIN_*) and the people's OPS_DEMO_* settings",
    )
    cmd.add_argument("--expect-found", action="store_true", help="fail on any record this run makes (a second run)")
    cmd.add_argument("--manifest", help="install the first team this manifest names (scripts/sample-team/teams/)")
    cmd.add_argument("--name", help="install another team under this name, its workflow and document type ids prefixed")
    cmd.add_argument(
        "--member",
        action="append",
        default=[],
        metavar="EMAIL:ROLE",
        help="a person outside the manifest who joins the team with ROLE; repeatable. Their password is in the "
        "environment variable --member-password-env names",
    )
    cmd.add_argument("--member-password-env", default="OPS_DEMO_MEMBER_PASSWORD")
    cmd.add_argument(
        "--workflow-prefix", default="", help="the prefix for workflow and document type ids (--name's own)"
    )
    cmd.add_argument(
        "--tool-access",
        action="append",
        default=[],
        metavar="MODULE_ID",
        help="a tool module another team owns that the team's workflows are granted; repeatable",
    )
    cmd.add_argument("--tool-access-team", help="the team that owns the --tool-access modules and decides the grants")
    cmd.add_argument("--tool-approver", help="a person who decides that team's tool access requests")
    cmd.add_argument("--tool-approver-password-env", default="OPS_DEMO_TOOL_APPROVER_PASSWORD")
    cmd.add_argument(
        "--no-levy",
        action="store_true",
        help="leave out the levy story's workflows and code module: their read runs on the documents model, a real one "
        "on staging; make court-order-demo makes them there",
    )
    return install(ap.parse_args())


if __name__ == "__main__":
    sys.exit(main())
