"""The team the demo videos film in, and what keeps it clean between takes.

    demo_team.py seed [--salesforce real|fake]     make the team: people, guide, secret, tool module, Salesforce on
    demo_team.py clean STORY [--confirm]           list what a story made (and any `[test] ` row) in the team; delete it
    demo_team.py scrub STORY                       fail if a filmed list holds a row the seed and the story do not name
    demo_team.py plan-clean ROWS.json --story S --team-id T     the rows clean would delete, as JSON (reads files only)

Everything goes through the HTTP API as the team's own people, the way sample_team.py seeds a team, and writes only into
the team it names. The seed also writes <run-dir>/seed.json: the team's id, its people, the guide's id and the rows the
seed left, which the recorder, the rehearsal and the scrub read, and appends the window of each write that changes the
team's members or policies to <run-dir>/team-writes.jsonl, which findings.py reads. The seed makes all of those writes
first and has everyone sign in again afterwards; none of this runs while a take does.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

import story as stories  # noqa: E402

TEAMS = HERE / "teams"
DEFAULT_TEAM = "wealth-desk"
TEST_PREFIX = "[test] "
SALESFORCE_APP = "plugin:opsai.salesforce"
# What a list route is, per kind of row: the service that holds it and the route. Clean can delete the first two.
KINDS: dict[str, tuple[str, str]] = {
    "agent": ("agents", "/v1/agents"),
    "kb": ("kb", "/v1/knowledge-bases"),
    "module": ("tools", "/v1/tool-modules"),
}
DELETABLE = {"agent", "kb"}
DEFAULT_RUN_DIR = Path(os.environ.get("VIDEO_RUN_DIR") or ROOT / ".run" / "videos")
TEAM_WRITES = "team-writes.jsonl"


# ── What clean deletes: a function of rows, so it can be checked without a stack ─────────────────────────────────────


def protected(spec: dict[str, Any]) -> set[tuple[str, str]]:
    """The rows the seed makes by name: a story may not claim one as its own, or clean would delete the seed."""
    out = {("kb", k["name"]) for k in spec.get("knowledge", [])}
    out |= {("module", m["name"]) for m in spec.get("toolModules", [])}
    out |= {("agent", a["name"]) for a in spec.get("agents", [])}
    return out


def plan_clean(
    rows: list[dict[str, Any]], creates: list[dict[str, Any]], team_id: str, seeded: set[tuple[str, str]]
) -> list[dict[str, Any]]:
    """The rows in `team_id` that a story made (by kind and name) or that carry the test prefix; nothing else. A
    conversation row is named by its agent, so an agent the story makes takes its conversations with it."""
    wanted = {(c["kind"], c["name"]) for c in creates}
    clash = sorted(wanted & seeded)
    if clash:
        raise SystemExit(f"clean: the story creates {clash}, which the seed makes; rename the story's row")
    wanted |= {("thread", c["name"]) for c in creates if c["kind"] == "agent"}
    doomed = [
        r
        for r in rows
        if r.get("teamId") == team_id and ((r["kind"], r["name"]) in wanted or str(r["name"]).startswith(TEST_PREFIX))
    ]
    return doomed


# ── Seed file and sessions ───────────────────────────────────────────────────────────────────────────────────────────


def manifest(team: str) -> dict[str, Any]:
    """A team file named without its extension (wealth-desk, claims-ops), from VIDEO_TEAMS_DIR first, then teams/."""
    for folder in stories.team_dirs():
        if (folder / f"{team}.json").exists():
            return json.loads((folder / f"{team}.json").read_text())
    names = ", ".join(sorted(p.stem for folder in stories.team_dirs() for p in folder.glob("*.json")))
    raise SystemExit(f"demo_team: no team file {team}.json; the team files are {names}")


def seed_path(run_dir: Path, team: str) -> Path:
    """One seed file per team file, so seeding one team leaves another team's seed, and its baseline, alone."""
    return run_dir / "seeds" / f"{team}.json"


def read_seed(run_dir: Path, team: str) -> dict[str, Any]:
    path = seed_path(run_dir, team)
    if not path.exists():
        raise SystemExit(f"demo_team: no {path}; run `make video-seed TEAM={team}` first")
    return json.loads(path.read_text())


def password() -> str:
    return os.environ.get("OPS_PLATFORM_DEMO_PASSWORD") or "northfield-demo"


def person(seed: dict[str, Any], who: str) -> Any:
    """A signed-in session in the seed's team for a person named by their seed key or their email."""
    from sample_team import service_urls, sign_in  # noqa: PLC0415

    people = seed["people"]
    email = people[who]["email"] if who in people else who
    return sign_in(service_urls(seed["origin"]), email, password(), seed["team"]["id"])


def admin_login(path: Path) -> tuple[str, str]:
    """The first admin's email and password from the stack's env file. Read only: sample_team.admin_env also writes a
    generated password into the file, which a shared stack's file must not get from a video."""
    from sample_team import read_env  # noqa: PLC0415

    if not path.exists():
        raise SystemExit(f"demo_team: no {path}; the stack's first admin is written there by the stack's start")
    env = read_env(path)
    email = env.get("OPS_DEMO_ADMIN_EMAIL") or env.get("OPS_BOOTSTRAP_ADMIN_EMAIL")
    secret = env.get("OPS_DEMO_ADMIN_PASSWORD") or env.get("OPS_BOOTSTRAP_ADMIN_PASSWORD")
    if not email or not secret:
        raise SystemExit(f"demo_team: {path} names no admin email and password")
    return email, secret


def admin_session(seed: dict[str, Any], admin_env: Path) -> Any:
    from sample_team import service_urls, sign_in  # noqa: PLC0415

    email, secret = admin_login(admin_env)
    return sign_in(service_urls(seed["origin"]), email, secret, seed["team"]["id"])


def live_rows(who: Any) -> list[dict[str, Any]]:
    from sample_team import every_row  # noqa: PLC0415

    rows: list[dict[str, Any]] = []
    for kind, (service, path) in KINDS.items():
        for r in every_row(who(service), path):
            name = r.get("name") or r.get("displayName") or ""
            # A row that names no team (a knowledge base list gives none, and shows unowned ones too) is never deleted.
            team = r.get("teamId") or r.get("ownerTeam")
            rows.append(
                {"kind": kind, "id": str(r["id"]), "name": str(name), "teamId": team if isinstance(team, str) else None}
            )
    return rows


def thread_rows(who: Any) -> list[dict[str, Any]]:
    """A person's own conversations: the chat list's and the agent Test panel's, which the chat list leaves out."""
    from sample_team import data, items  # noqa: PLC0415

    found: dict[str, dict[str, Any]] = {}
    api = who("agents")
    for test in ("false", "true"):
        for n in range(1, 200):
            page = data(api.get("/v1/threads", params={"page": n, "pageSize": 50, "test": test}))
            found.update({str(t["threadId"]): t.get("metadata") or {} for t in items(page)})
            meta = page.get("pagination") if isinstance(page, dict) else None
            if not (meta or {}).get("hasNext"):
                break
    rows = []
    for thread, held in found.items():
        if held.get("hidden"):
            continue  # already deleted: the route hides a conversation and keeps listing it
        # A conversation is named by its agent, so clean removes every conversation with an agent the story made;
        # a title with the test prefix marks a rehearsal's own.
        title = str(held.get("title") or "")
        name = title if title.startswith(TEST_PREFIX) else str(held.get("agentName") or "")
        rows.append({"kind": "thread", "id": thread, "name": name, "teamId": who.team})
    return rows


# ── seed ─────────────────────────────────────────────────────────────────────────────────────────────────────────────


def render_pdf(html: Path, out: Path) -> bytes:
    """The guide's PDF, printed from its HTML by headless Chromium, so no binary lives in the repository."""
    done = subprocess.run(
        ["node", str(HERE / "render_pdf.mjs"), str(html), str(out)],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        timeout=120,
    )
    if done.returncode != 0:
        raise SystemExit(f"seed: rendering {html.name} failed: {(done.stdout + done.stderr).strip()[:300]}")
    return out.read_bytes()


def ensure_guide(who: Any, base: dict[str, Any], run_dir: Path) -> str:
    """The knowledge base and its documents (a PDF rendered from HTML, or Markdown), uploaded as the console does."""
    from sample_team import data, items, say, upload  # noqa: PLC0415

    kb = who("kb")
    listed = items(data(kb.get("/v1/knowledge-bases", params={"search": base["name"], "pageSize": 100})))
    # A knowledge base row names no team; the seed makes it owned by the builder, so the owner tells it from another's.
    found = next((b for b in listed if b["name"].lower() == base["name"].lower() and b.get("owner") == who.email), None)
    if found and any(s.get("itemsContributed") for s in found.get("sources") or []):
        say("FOUND", f"knowledge base {base['name']}", found["id"])
        return str(found["id"])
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
    sources = [x.get("sourceId") for x in made.get("sources") or []]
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
    ids = []
    for doc in base["documents"]:
        if "html" in doc:
            body, mime = render_pdf(HERE / "assets" / doc["html"], run_dir / doc["name"]), "application/pdf"
        else:
            body, mime = doc["text"].encode(), "text/markdown"
        ids.append(upload(who, doc["name"], body, mime, "knowledge_source"))
    data(kb.post(f"/v1/sources/{source['id']}/files", json={"fileIds": ids}))
    run = data(kb.post(f"/v1/sources/{source['id']}/sync"))
    say(
        "MADE",
        f"knowledge base {base['name']}",
        f"{made['id']}, {len(ids)} documents, sync {json.dumps(run.get('counts'))}",
    )
    return str(made["id"])


def ensure_document_type(builder: Any, kind: dict[str, Any], run_dir: Path) -> None:
    """A document type the team owns, with its fields and a sample file printed from HTML. Its id is workspace-wide,
    so an id another team holds fails the seed rather than reusing that team's type."""
    from sample_team import data, say, upload  # noqa: PLC0415

    docs = builder("documents")
    held = docs.get(f"/v1/document-types/{kind['id']}")
    if held.status_code == 200:
        say("FOUND", f"document type {kind['name']}", kind["id"])
        return
    sample = kind["sample"].replace(".html", ".pdf")
    body = render_pdf(HERE / "assets" / kind["sample"], run_dir / sample)
    fid = upload(builder, sample, body, "application/pdf", "document_type_sample")
    made = docs.post(
        "/v1/document-types",
        json={k: kind[k] for k in ("id", "name", "description", "fields")} | {"sampleFileId": fid},
    )
    if made.status_code == 409:
        raise SystemExit(f"seed: document type id {kind['id']} is another team's; give the team file another id")
    data(made)
    say("MADE", f"document type {kind['name']}", f"{kind['id']}, {len(kind['fields'])} fields")


def ensure_module(builder: Any, admin: Any, spec: dict[str, Any]) -> None:
    """A tool module the team owns, from an OpenAPI document, reviewed and approved by the workspace's security team."""
    from sample_team import Refused, data, items, say, sign_in  # noqa: PLC0415

    api = builder("tools")
    # The list answers for every team, so another team's module of this name must not stand in for the seed's own: the
    # review below would be posted to that team's module.
    listed = [
        m
        for m in items(data(api.get("/v1/tool-modules", params={"search": spec["name"], "pageSize": 50})))
        if (m.get("teamId") or m.get("ownerTeam")) == builder.team
    ]
    if any(m["name"] == spec["name"] and m.get("status") == "published" for m in listed):
        say("FOUND", f"module {spec['name']}")
        return
    try:
        found = data(api.post("/v1/tool-modules/discover", json=spec["source"]))
        made = next((m for m in listed if m["name"] == spec["name"]), None) or data(
            api.post(
                "/v1/tool-modules",
                json={
                    "name": spec["name"],
                    "displayName": spec["displayName"],
                    "system": found["system"],
                    "type": "openapi",
                    "endpoint": found["endpoint"],
                    "operations": spec["operations"],
                    "source": spec["source"],
                },
            )
        )
        data(
            api.post(
                f"/v1/tool-modules/{made['id']}/reviews",
                json={"note": spec.get("note", "Read-only lookups for advisors.")},
            )
        )
        waiting = next(
            v for v in data(api.get(f"/v1/tool-modules/{made['id']}"))["versions"] if v["status"] == "in_review"
        )
        security_team = str(data(admin("platform").get("/v1/me"))["securityTeamId"])
        security = sign_in(admin.urls, admin.email, admin.password, security_team)
        decided = security("agents").post(
            f"/v1/publish-requests/{waiting['reviewId']}/decision",
            json={"decision": "approved", "reason": "Read-only lookups; the key stays in the team's secrets."},
        )
        say(
            "MADE" if decided.status_code < 300 else "FAIL",
            f"module {spec['name']}",
            f"{made['id']} {decided.status_code}",
        )
    except Refused as refused:
        say("FAIL", f"module {spec['name']}", str(refused))


def ensure_publish_review(admin: Any, modes: dict[str, str]) -> None:
    """The team's publish review per area. A dev stack publishes at once under the default, so the filmed review (a
    second publisher approving) only happens when the team asks for one."""
    from sample_team import data, say  # noqa: PLC0415

    data(admin("platform").put("/v1/policies/publishReview", json={"value": modes}))
    say("MADE", "publish review", ", ".join(f"{area}: {mode}" for area, mode in modes.items()))


def ensure_team_switches(admin: Any, team: str, keys: list[str]) -> None:
    """Per-team switches the story needs on (aiSteps for a workflow with AI steps). A write sets the switch for the
    team the admin is signed in to; the read answers every team's, so this team's entry says whether it is on."""
    from sample_team import data, say  # noqa: PLC0415

    api = admin("platform")
    for key in keys:
        current = data(api.get(f"/v1/policies/{key}")).get("value")
        if isinstance(current, dict) and current.get(team) is True:
            say("FOUND", f"switch {key}", "on")
            continue
        data(api.put(f"/v1/policies/{key}", json={"value": True}))
        say("MADE", f"switch {key}", "on for the team")


def ensure_salesforce(admin: Any, mode: str) -> None:
    """Salesforce on for the team, each person signing in to their own account: the team's credential first."""
    from sample_team import ROOT as SAMPLE_ROOT  # noqa: PLC0415
    from sample_team import data, items, read_env, say  # noqa: PLC0415

    values = {**read_env(SAMPLE_ROOT / ".env"), **os.environ} if (SAMPLE_ROOT / ".env").exists() else dict(os.environ)
    if mode == "real":
        client, secret = values.get("SF_TEST_CLIENT_ID"), values.get("SF_TEST_CLIENT_CONSUMER_SECRET")
        if not client or not secret:
            say(
                "FAIL",
                "salesforce",
                "SF_TEST_CLIENT_ID and SF_TEST_CLIENT_CONSUMER_SECRET are not in .env or the environment",
            )
            return
    else:
        client, secret = "demo-desk", "demo-desk-secret"
    tools = admin("tools")
    ours = [
        c
        for c in items(data(tools.get("/v1/app-credentials", params={"app": SALESFORCE_APP})))
        if c.get("teamId") == admin.team
    ]
    credential = (
        ours[0]
        if ours
        else data(
            tools.post(
                "/v1/app-credentials",
                json={"app": SALESFORCE_APP, "clientId": client, "name": "Wealth Advisory Desk Salesforce"},
            )
        )
    )
    data(tools.put(f"/v1/app-credentials/{credential['id']}/secret", json={"clientSecret": secret}))
    data(
        tools.put(
            f"/v1/apps/{SALESFORCE_APP}/team",
            json={
                "enabled": True,
                "credentialId": credential["id"],
                "signIn": "person",
                "accountName": "Wealth Advisory Desk Salesforce",
            },
        )
    )
    say("MADE" if not ours else "FOUND", "salesforce", f"credential {credential['id']}, each person signs in ({mode})")


def sign_in_salesforce(seed: dict[str, Any], who: str, mode: str) -> bool:
    """Signs a person in to the team's Salesforce: the JWT bearer flow for the real org, the fake's pop-up otherwise."""
    from sample_team import say  # noqa: PLC0415

    email = seed["people"][who]["email"]
    if mode == "real":
        cmd = [sys.executable, str(HERE / "sf_signin_person.py"), "env", "--as", email]
        env = {**os.environ, "OPS_SIGNIN_TEAM": seed["team"]["id"], "OPS_ENV_FILE": str(ROOT / ".env")}
    else:
        cmd = ["node", str(HERE / "sign_in_fake_salesforce.mjs"), email, seed["team"]["id"]]
        env = {**os.environ, "OPS_VIDEO_ORIGIN": seed["origin"]}
    done = subprocess.run(cmd, capture_output=True, check=False, text=True, cwd=ROOT, env=env, timeout=180)
    ok = done.returncode == 0
    tail = (done.stdout + done.stderr).strip().splitlines()[-1:] or [""]
    say("MADE" if ok else "FAIL", f"salesforce sign-in for {who} ({mode})", tail[0][:200])
    return ok


@contextlib.contextmanager
def team_write(run_dir: Path, what: str) -> Iterator[None]:
    """Logs the window (epoch ms) of a write that changes who may do what. After one, every token issued before it gets
    one 401, so findings.py names a write that falls inside a take as the cause of the 401s that follow it."""
    start = int(time.time() * 1000)
    try:
        yield
    finally:
        run_dir.mkdir(parents=True, exist_ok=True)
        with (run_dir / TEAM_WRITES).open("a") as log:
            log.write(json.dumps({"what": what, "from": start, "to": int(time.time() * 1000)}) + "\n")


def seed(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(ROOT / "scripts"))
    from sample_team import (  # noqa: PLC0415
        FAILED,
        ensure_people,
        ensure_team,
        ensure_team_secret,
        local,
        service_urls,
        settled,
        sign_in,
    )

    spec = manifest(args.team)
    urls = service_urls(args.origin)
    email, secret = admin_login(args.admin_env)
    admin = sign_in(urls, email, secret)
    # Before the team is made: a refused seed must leave nothing behind on a stack that is not local.
    if not local(admin):
        raise SystemExit("seed: the demo videos run against a local stack only")
    team = ensure_team(admin, spec["team"])
    admin = sign_in(urls, email, secret, team)
    with team_write(args.run_dir, "members and invitations"):
        made = ensure_people(admin, team, spec["people"], password())
    with team_write(args.run_dir, "publish review policy"):
        ensure_publish_review(admin, spec["publishReview"])
        ensure_team_switches(admin, team, spec.get("teamSwitches", []))
    # Each invitation and the review policy change the team's permissions, so everyone signs in again once all are in.
    # Every write that does is above this line, so nothing after it makes a token a take holds go stale.
    people = {k: settled(sign_in(urls, p.email, password(), team)) for k, p in made.items()}
    admin = settled(admin)
    builder = people[spec.get("builder", "advisor")]
    args.run_dir.mkdir(parents=True, exist_ok=True)
    knowledge = {base["name"]: ensure_guide(builder, base, args.run_dir) for base in spec.get("knowledge", [])}
    for secret_spec in spec.get("secrets", []):
        ensure_team_secret(admin, team, secret_spec["name"], secret_spec["value"])
    for module in spec.get("toolModules", []):
        ensure_module(builder, admin, module)
    for kind in spec.get("documentTypes", []):
        ensure_document_type(builder, kind, args.run_dir)
    if spec.get("salesforceSignIn"):
        ensure_salesforce(admin, args.salesforce)
    state = {
        "origin": args.origin,
        "teamFile": args.team,
        "team": {"id": team, "name": spec["team"]["name"]},
        "people": {k: {"email": p.email, "name": made[k].name} for k, p in people.items()},
        "knowledge": knowledge,
        "salesforce": args.salesforce,
    }
    seeded = {"origin": args.origin, "team": state["team"], "people": state["people"]}
    # What the team holds now is what scrub allows later; a row a take left behind is not part of the seed.
    state["baseline"] = [
        {"kind": r["kind"], "name": r["name"]}
        for r in live_rows(admin_session(seeded, args.admin_env))
        if not r["name"].startswith(TEST_PREFIX)
    ]
    seed_path(args.run_dir, args.team).parent.mkdir(parents=True, exist_ok=True)
    seed_path(args.run_dir, args.team).write_text(json.dumps(state, indent=2) + "\n")
    for who in spec.get("salesforceSignIn", []):
        sign_in_salesforce(state, who, args.salesforce)
    print(f"\n{len(FAILED)} failed", flush=True)
    return 1 if FAILED else 0


# ── clean and scrub ──────────────────────────────────────────────────────────────────────────────────────────────────


def read_seed_for(args: argparse.Namespace, story: dict[str, Any]) -> dict[str, Any]:
    """The seed of the team the story films, with its origin replaced by --origin when one was passed: the file records
    the console the seed ran against, which a later run on another port or host must be able to override."""
    state = read_seed(args.run_dir, stories.team_file(story))
    return {**state, "origin": args.origin} if args.origin else state


def clean(args: argparse.Namespace) -> int:
    story = stories.load(args.story)
    seed_state = read_seed_for(args, story)
    who = admin_session(seed_state, args.admin_env)
    team = seed_state["team"]["id"]
    creates = story.get("creates") or []
    seeded = protected(manifest(seed_state.get("teamFile", DEFAULT_TEAM)))
    doomed = [dict(r, owner=None) for r in plan_clean(live_rows(who), creates, team, seeded)]
    # A conversation belongs to its person, so each seeded person's own list is read and cleaned in their own session.
    sessions = {key: person(seed_state, key) for key in seed_state["people"]}
    for key, session in sessions.items():
        doomed += [dict(r, owner=key) for r in plan_clean(thread_rows(session), creates, team, set())]
    for row in doomed:
        print(f"{'DELETE' if args.confirm else 'WOULD DELETE'} {row['kind']} {row['id']} {row['name']}")
    if not doomed:
        print("clean: nothing of the story's is left")
    if not args.confirm:
        if doomed:
            print("nothing deleted: add CONFIRM=1 to delete these", file=sys.stderr)
        return 0
    failed = 0
    for row in doomed:
        if row["kind"] == "thread":
            gone = sessions[row["owner"]]("agents").delete(f"/v1/threads/{row['id']}")
            if gone.status_code >= 400 and gone.status_code != 404:
                print(
                    f"FAIL deleting conversation {row['name']!r}: {gone.status_code} {gone.text[:160]}", file=sys.stderr
                )
                failed += 1
            continue
        if row["kind"] not in DELETABLE:
            print(f"FAIL clean has no delete route for a {row['kind']}: {row['name']}", file=sys.stderr)
            failed += 1
            continue
        service, path = KINDS[row["kind"]]
        held = who(service).get(f"{path}/{row['id']}")
        if held.status_code == 404:
            continue
        if (held.json().get("data") or {}).get("teamId") != team:
            print(f"FAIL {row['name']} is not in team {team}; not deleted", file=sys.stderr)
            failed += 1
            continue
        gone = who(service).delete(f"{path}/{row['id']}")
        if gone.status_code >= 400:
            print(f"FAIL deleting {row['kind']} {row['name']}: {gone.status_code} {gone.text[:160]}", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


def scrub(args: argparse.Namespace) -> int:
    story = stories.load(args.story)
    seed_state = read_seed_for(args, story)
    allowed = {(r["kind"], r["name"]) for r in seed_state["baseline"]} | {
        (c["kind"], c["name"]) for c in story.get("creates") or []
    }
    extra = [
        r
        for r in live_rows(admin_session(seed_state, args.admin_env))
        if (r["kind"], r["name"]) not in allowed or r["name"].startswith(TEST_PREFIX)
    ]
    for row in extra:
        shown = f"{row['kind']} {row['name']!r} ({row['id']})"
        print(f"FAIL scrub: {shown} is on a filmed list and is neither the seed nor this story's")
    if extra:
        print("run `make video-clean STORY=<story> CONFIRM=1`, or remove them by hand", file=sys.stderr)
        return 1
    print(f"scrub: the team holds only the seed and what {args.story} creates")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    run_dir = Path(os.environ.get("OPS_RUN_DIR") or ROOT / ".run")
    ap.add_argument("--admin-env", type=Path, default=run_dir / "dev-admin.env")
    console = f"http://localhost:{os.environ.get('OPS_CONSOLE_PORT', '3016')}"
    # No default here: clean and scrub tell an origin passed on the command line from none and fall back to the seed's.
    ap.add_argument("--origin", default=None)
    ap.add_argument("--team", default=DEFAULT_TEAM, help="the team file under teams/, without .json")
    sub = ap.add_subparsers(dest="command", required=True)
    one = sub.add_parser("seed")
    one.add_argument("--salesforce", choices=["real", "fake"], default="real")
    for name in ("clean", "scrub"):
        cmd = sub.add_parser(name)
        cmd.add_argument("story")
        if name == "clean":
            cmd.add_argument("--confirm", action="store_true")
    plan = sub.add_parser("plan-clean")
    plan.add_argument("rows", type=Path)
    plan.add_argument("--story", required=True)
    plan.add_argument("--team-id", required=True)
    args = ap.parse_args()
    if args.command == "seed" and args.origin is None:
        args.origin = console
    if args.command == "plan-clean":
        story = stories.load(args.story)
        rows = json.loads(args.rows.read_text())
        print(json.dumps(plan_clean(rows, story.get("creates") or [], args.team_id, protected(manifest(args.team)))))
        return 0
    sys.path.insert(0, str(ROOT / "scripts"))
    return {"seed": seed, "clean": clean, "scrub": scrub}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
