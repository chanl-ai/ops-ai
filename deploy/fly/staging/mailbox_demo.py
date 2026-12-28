"""The court order demo on an install, through its public API: set up, then shown to work from the notice to the answer
in its sender's inbox (docs/console/mailbox-demo.md).

    make court-order-demo                              the local stack, the notice uploaded
    make court-order-demo MODE=mail                    the notice emailed, the answers read in the sender's inbox
    make court-order-demo ENV=staging [MODE=mail]      staging, with the files of the staging config folder
    make court-order-demo ENV=staging SETUP_ONLY=1     set up only; make stg-db-reset does this after its deploy

`setup` repairs what is missing and leaves the rest. The team is found by its name; the second person, who approves
what the admin publishes, is invited again when the install no longer knows them; then the egress hosts, the bank
module, the levy agent and its handbook, the document type, the code module, the mailbox with its secret, and the
workflows. Each line says FOUND, MADE, FIXED, NOTE, SKIP or FAIL; the first FAIL ends it. A second run changes nothing
and says so. The steps are the sample team installer's own (scripts/sample_team.py), so installing the whole sample team
under the same name finds these records.

`run` is `setup`, then the walk (scripts/court_order_walk.py): PASS, FAIL or SKIP per step, the exit status the number
of failures, and the links to open. It restarts nothing and every wait has a limit.

Settings a person supplies, from the environment or --mail-env (KEY=value lines, mode 600), never printed:

    OPS_DEMO_MAILBOX, OPS_DEMO_IMAP, OPS_DEMO_REPLY_SMTP   the team's mailbox, and host:port of its servers
    OPS_DEMO_MAILBOX_PASSWORD                              its password, needed until the team's secret holds it
    OPS_DEMO_SENDER, OPS_DEMO_SENDER_PASSWORD              the mailbox that sends the notice and gets the answers
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import court_order_walk as story  # noqa: E402
import sample_team as team_of  # noqa: E402
from sample_team import Refused, Session, data, say  # noqa: E402
from stg_env import bank_origin, load  # noqa: E402

TEAM = "Harbor & Pine Operations"
# Gmail and Microsoft 365 (IMAP and SMTP, or Graph and its sign-in), so a person can connect their own mailbox.
MAIL_HOSTS = (
    "imap.gmail.com",
    "smtp.gmail.com",
    "outlook.office365.com",
    "smtp.office365.com",
    "graph.microsoft.com",
    "login.microsoftonline.com",
)
AGAIN = {"staging": "make court-order-demo ENV=staging SETUP_ONLY=1", "local": "make court-order-demo SETUP_ONLY=1"}
WAIT_S = float(os.environ.get("DEMO_WAIT_SECONDS", "180"))
CONSOLE_WAIT_S = 900.0


class Halted(Exception):
    """A setup step failed; its FAIL line is printed and nothing after it is tried."""


@contextmanager
def step(what: str) -> Iterator[None]:
    """One step of the setup: whatever refuses it is its FAIL line, and a step that said FAIL ends the setup."""
    before = len(team_of.FAILED)
    try:
        yield
    except Halted:
        raise
    except (Exception, SystemExit) as e:  # whatever stops a step is its FAIL line, never a traceback
        known = isinstance(e, (Refused, SystemExit))
        say("FAIL", what, str(e)[:400] if known else f"{type(e).__name__}: {e}"[:400])
    if len(team_of.FAILED) > before:
        raise Halted


def read_env(path: Path | None) -> dict[str, str]:
    return team_of.read_env(path) if path is not None and path.exists() else {}


def write_env(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))


# ── People ───────────────────────────────────────────────────────────────────────────────────────────────────────


def asked_to_sign_in(platform: str, email: str, password: str) -> httpx.Response:
    """One sign-in. It is tried again only when the platform did not answer or answered 5xx: the first request after a
    quiet spell can meet a closed pool, while a wrong password counts towards the lockout each time."""
    for wait in (1.5, 3.0, None):
        try:
            r = httpx.post(f"{platform}/v1/auth/sign-in", json={"email": email, "password": password}, timeout=30)
            if r.status_code < 500 or wait is None:
                return r
        except httpx.TransportError:
            if wait is None:
                raise
        time.sleep(wait)
    raise AssertionError("unreachable")


def sign_in(platform: str, email: str, password: str) -> dict[str, Any]:
    r = asked_to_sign_in(platform, email, password)
    if r.status_code == 429:
        raise locked(email)
    if r.status_code != 200:
        raise SystemExit(f"{email} cannot sign in: {r.status_code} {Refused(r).code}")
    return dict(data(r))


def locked(email: str) -> SystemExit:
    return SystemExit(f"{email} is locked after wrong passwords; run this again in 15 minutes")


def second_person(admin: Session, people: Path) -> tuple[str, str]:
    """The approver's email and password, one that signs in: publish reviews need a second person. The saved person is
    kept while their sign-in works, and invited again under the same address when the install no longer knows them. An
    admin cannot give an existing account a new password, so an address that has another one is replaced."""
    known = read_env(people)
    domain = admin.email.rpartition("@")[2]
    saved = known.get("APPROVER_EMAIL") if known.get("APPROVER_PASSWORD") else None
    if saved:
        r = asked_to_sign_in(admin.urls["platform"], saved, known["APPROVER_PASSWORD"])
        if r.status_code == 429:
            raise locked(saved)
        if r.status_code != 401:
            data(r)
            say("FOUND", "second person", saved)
            return saved, known["APPROVER_PASSWORD"]
        if invited(admin, saved, known["APPROVER_PASSWORD"]):
            say("MADE", "second person", f"{saved}, invited again: the install no longer knew them")
            return saved, known["APPROVER_PASSWORD"]
    password = secrets.token_urlsafe(18)
    fresh = f"approver-{secrets.token_hex(3)}@{domain}"
    for email in [fresh] if saved else [f"approver@{domain}", fresh]:
        if not invited(admin, email, password):
            continue
        write_env(people, {**known, "APPROVER_EMAIL": email, "APPROVER_PASSWORD": password})
        if saved:
            why = f"{email} in place of {saved}, whose saved password is wrong; kept in {people}"
            say("FIXED", "second person", why)
        else:
            say("MADE", "second person", f"{email}; the password is kept in {people}")
        return email, password
    raise SystemExit(f"no invitation could be made for {fresh}")


def invited(admin: Session, email: str, password: str) -> bool:
    """`email` invited to the admin's team as an approver, and accepted as a new person with `password`. False when the
    address already has an account; the invitation it cannot use is taken back."""
    api = admin("platform")
    answer = data(api.post("/v1/settings/members/invite", json={"emails": [email], "role": "approver"}))
    token = (answer.get("invites") or [{}])[0].get("token")
    if not token:
        return False
    accepted = httpx.post(
        f"{admin.urls['platform']}/v1/invites/{token}/accept",
        json={"name": "Demo Approver", "password": password},
        timeout=30,
    )
    if accepted.status_code == 401:
        rows = team_of.every_row(api, "/v1/settings/members")
        ids = [m["id"] for m in rows if m["email"].lower() == email.lower() and m["status"] == "invited"]
        if ids:
            # Tidying up: a refusal leaves one unused invitation, which is no reason to stop the setup.
            api.post("/v1/settings/members/delete", json={"ids": ids})
        return False
    data(accepted)
    return True


# ── Where the demo is ────────────────────────────────────────────────────────────────────────────────────────────


@dataclass
class Place:
    """Where the demo is set up, and with what."""

    env: str
    origin: str
    admin_env: Path
    people: Path
    bank: str
    bank_keys: dict[str, str] = field(repr=False)
    mail: dict[str, str] = field(repr=False)
    ranges: list[str]
    bank_transport: httpx.BaseTransport | None = None
    # The dev stack's mail stand-ins: GreenMail holds the mailbox, Mailpit every inbox outside the bank.
    dev_mail: bool = False

    @property
    def bank_host(self) -> str:
        return urlparse(self.bank).hostname or self.bank

    def bank_client(self) -> httpx.Client:
        key = {"X-Api-Key": self.bank_keys["FAKE_BANK_KEY"]}
        return httpx.Client(base_url=self.bank, headers=key, transport=self.bank_transport, timeout=60)


MAIL_NAMES = (
    "OPS_DEMO_MAILBOX",
    "OPS_DEMO_IMAP",
    "OPS_DEMO_REPLY_SMTP",
    "OPS_DEMO_MAIL_TLS",
    "OPS_DEMO_MAILBOX_PASSWORD",
    "OPS_DEMO_SENDER",
    "OPS_DEMO_SENDER_PASSWORD",
    "OPS_DEMO_SENDER_SMTP",
    "OPS_DEMO_SENDER_IMAP",
    "OPS_DEMO_SENDER_MAILPIT",
)


def place_of(a: argparse.Namespace) -> Place:
    run_dir = Path(os.environ.get("OPS_RUN_DIR") or ROOT / ".run")
    transport: httpx.BaseTransport | None = None
    if a.env == "staging":
        conf = Path(os.environ.get("OPS_STAGING_CONFIG") or Path.home() / ".config" / "ops-ai")
        origin = a.origin or f"https://{load()['STG_APP']}.fly.dev"
        admin_env, people = conf / "staging-admin.env", conf / "staging-demo-people.env"
        bank, bank_env, mail_env = a.bank or bank_origin(), conf / "staging-bank.env", conf / "staging-demo-mail.env"
    else:
        origin = a.origin or f"http://localhost:{os.environ.get('OPS_CONSOLE_PORT', '3016')}"
        admin_env, people = run_dir / "dev-admin.env", run_dir / "demo-people.env"
        bank, bank_env, mail_env = a.bank or story.DEV_BANK, run_dir / "demo-bank.env", run_dir / "demo-mail.env"
        if not a.bank:
            transport = story.dev_bank()
    keys = read_env(a.bank_env or bank_env)
    if a.env == "local":
        keys = {"FAKE_BANK_KEY": "dev-bank-key", "FAKE_BANK_WEBHOOK_SECRET": "dev-webhook-secret", **keys}
    mail = read_env(a.mail_env or mail_env) | {n: os.environ[n] for n in MAIL_NAMES if os.environ.get(n)}
    return Place(
        env=a.env,
        origin=origin.rstrip("/"),
        admin_env=(a.admin_env or admin_env).expanduser(),
        people=(a.people or people).expanduser(),
        bank=bank.rstrip("/"),
        bank_keys=keys,
        mail=mail,
        ranges=a.egress_range,
        bank_transport=transport,
        dev_mail=a.env == "local" and "OPS_DEMO_MAILBOX" not in mail,
    )


# ── Setup ────────────────────────────────────────────────────────────────────────────────────────────────────────


@dataclass
class Ready:
    """What the setup left: who acts, and the team's own ids."""

    admin: Session
    approver: Session
    intake: str
    reply_document: str
    upload_document: str
    mailbox: str | None


def ensure_egress(security: Session, hosts: list[str], ranges: list[str]) -> None:
    listed = data(security("tools").get("/v1/egress"))
    have = {str(x["host"]) for x in listed["hosts"]} | {str(x["cidr"]) for x in listed["ranges"]}
    for kind, wanted in (("hosts", hosts), ("ranges", ranges)):
        for value in dict.fromkeys(wanted):
            if value in have:
                say("FOUND", f"egress {value}")
                continue
            data(security("tools").post(f"/v1/egress/{kind}", json={"value": value, "note": "Court order demo"}))
            say("MADE", f"egress {value}")


def court_order_only(spec: dict[str, Any]) -> dict[str, Any]:
    """A team's manifest cut to the court order story: its workflows, the levy agent and what that agent reads."""
    spec["workflows"] = [w for w in spec["workflows"] if team_of.levy_story(w)]
    spec["agents"] = [a for a in spec["agents"] if a["key"] == "levy"]
    for kind, key in (("knowledge", "key"), ("skills", "name"), ("guardrails", "name")):
        used = {n for a in spec["agents"] for n in a.get(kind, [])}
        spec[kind] = [x for x in spec[kind] if x[key] in used]
    return spec


def missing_mailbox(env: str, command: str, mode: str | None, mailbox: str | None) -> bool:
    """Whether the demo lacks a mailbox it needs: to walk by email, and always after a setup of staging, where the reset
    would otherwise end green with nothing for a notice to arrive in."""
    return mailbox is None and (mode == "mail" or (env == "staging" and command == "setup"))


def setup(place: Place, team: str, command: str = "setup", mode: str | None = None) -> Ready:
    if not place.admin_env.exists():
        say(
            "FAIL",
            "admin",
            f"no {place.admin_env}: it holds OPS_BOOTSTRAP_ADMIN_EMAIL and OPS_BOOTSTRAP_ADMIN_PASSWORD",
        )
        raise Halted
    spec = court_order_only(team_of.team_spec(team))
    with step("admin"):
        env = read_env(place.admin_env)
        email = env.get("OPS_DEMO_ADMIN_EMAIL") or env["OPS_BOOTSTRAP_ADMIN_EMAIL"]
        password = env.get("OPS_DEMO_ADMIN_PASSWORD") or env["OPS_BOOTSTRAP_ADMIN_PASSWORD"]
        urls = team_of.service_urls(place.origin)
        token = str(sign_in(urls["platform"], email, password)["token"])
        first = Session(urls, token, email, None, password)
        security_team = str(data(first("platform").get("/v1/me"))["securityTeamId"])
        security = team_of.sign_in(urls, email, password, security_team)
    with step("second person"):
        approver_email, approver_password = second_person(security, place.people)
    with step(f"team {team}"):
        team_id = team_of.ensure_team(first, spec["team"])
        admin = team_of.sign_in(urls, email, password, team_id)
        approver = team_of.sign_in(urls, approver_email, approver_password, team_id)
        for joined in (security_team, team_id):
            team_of.join_team(admin, approver, joined, "approver")
        # A token issued before the last invitation is refused, so each person signs in once more when needed.
        admin, approver = team_of.settled(admin), team_of.settled(approver)
        security = team_of.settled(team_of.sign_in(urls, email, password, security_team))
        reviewer = team_of.sign_in(urls, approver_email, approver_password, security_team)
        team_of.ADMIN[:] = [admin]
    mail_hosts = [
        team_of.hostport(place.mail[n])[0] for n in ("OPS_DEMO_IMAP", "OPS_DEMO_REPLY_SMTP") if n in place.mail
    ]
    with step("egress"):
        ensure_egress(security, [*MAIL_HOSTS, *mail_hosts, place.bank_host], place.ranges)
    with step("bank module"):
        missing = [n for n in ("FAKE_BANK_KEY", "FAKE_BANK_WEBHOOK_SECRET") if not place.bank_keys.get(n)]
        if missing:
            say("FAIL", "bank module", f"{', '.join(missing)} not set (--bank-env, or staging-bank.env)")
            raise Halted
        team_of.ensure_team_secret(admin, team_id, spec["fakes"]["bank"]["secret"], place.bank_keys["FAKE_BANK_KEY"])
        team_of.ensure_team_secret(admin, team_id, "LEVY_WEBHOOK_SECRET", place.bank_keys["FAKE_BANK_WEBHOOK_SECRET"])
        team_of.ensure_bank_module(admin, admin, host=place.bank_host, reviewer=reviewer)
    with step("levy agent"):
        knowledge = team_of.ensure_knowledge(admin, spec["knowledge"])
        pins = {
            "skills": team_of.ensure_skills(admin, approver, spec["skills"]),
            "guardrails": team_of.ensure_guardrails(admin, approver, spec["guardrails"]),
        }
        alias = env.get("OPS_DEMO_LIVE_MODEL_ALIAS") or env.get("OPS_DEMO_MODEL_ALIAS") or "default"
        agents = team_of.ensure_agents(admin, approver, spec["agents"], knowledge, alias, pins=pins)
    with step("code module"):
        team_of.ensure_code_modules(admin, reviewer, spec["codeModules"])
    with step("document type"):
        team_of.ensure_document_types(admin, spec)
    mailbox: str | None = None
    with step("mailbox"):
        mailbox = team_mailbox(place, admin, spec["mailbox"])
    with step("workflows"):
        ids = {w["key"]: w["id"] for w in spec["workflows"]}
        names = {f"agent:{k}": v for k, v in agents.items()} | team_of.ids_by_key(spec)
        wanted = [w for w in spec["workflows"] if mailbox or not w.get("needsMailbox")]
        team_of.ensure_workflows(admin, approver, wanted, names, mailbox)
    changed = len(team_of.CHANGED)
    print(f"\n{changed} made or fixed" if changed else "\nnothing made: everything was already there", flush=True)
    with step("mailbox"):
        # Last, so the notice can still be uploaded while a person finds the settings.
        if missing_mailbox(place.env, command, mode, mailbox):
            say("FAIL", "mailbox", "set OPS_DEMO_MAILBOX and the names beside it: no notice can arrive by email")
    return Ready(admin, approver, ids["levy_mail"], ids["levy_reply_document"], ids["levy_document"], mailbox)


def team_mailbox(place: Place, admin: Session, spec: dict[str, Any]) -> str | None:
    """The mailbox the team's notices arrive in: the one the settings name, else one the team has connected already."""
    if place.dev_mail:
        return team_of.ensure_mailbox(admin, admin, {}, spec)
    if place.mail.get("OPS_DEMO_MAILBOX"):
        missing = [n for n in ("OPS_DEMO_IMAP", "OPS_DEMO_REPLY_SMTP") if not place.mail.get(n)]
        if missing:
            say("FAIL", "mailbox", f"{', '.join(missing)} not set; each is host:port")
            raise Halted
        return team_of.ensure_mailbox(
            admin, admin, {"OPS_DEMO_MAIL_TLS": "1", **place.mail}, spec, password_required=True
        )
    boxes = team_of.items(data(admin("agents").get("/v1/channels/mailboxes")))
    if boxes:
        say("FOUND", f"mailbox {boxes[0]['address']}", str(boxes[0]["id"]))
        return str(boxes[0]["address"])
    say("SKIP", "mailbox", "OPS_DEMO_MAILBOX is not set, so the notice can only be uploaded")
    return None


# ── The run ──────────────────────────────────────────────────────────────────────────────────────────────────────


def sending_box(place: Place) -> story.MailBox:
    """The mailbox the notice is sent from, which is where the answers have to arrive."""
    if place.dev_mail:
        env = os.environ.get
        return story.MailBox(
            "clerk@court.example",
            f"{env('OPS_GREENMAIL_HOST', '127.0.0.1')}:{env('OPS_GREENMAIL_SMTP_PORT', '3025')}",
            mailpit=f"http://{env('OPS_MAILPIT_HOST', '127.0.0.1')}:{env('OPS_MAILPIT_HTTP_PORT', '8025')}",
        )
    mail = place.mail
    mailpit = mail.get("OPS_DEMO_SENDER_MAILPIT", "")
    wanted = ["OPS_DEMO_MAILBOX", "OPS_DEMO_SENDER"] + ([] if mailpit else ["OPS_DEMO_SENDER_PASSWORD"])
    missing = [n for n in wanted if not mail.get(n)]
    if missing:
        say("FAIL", "sender's mailbox", f"{', '.join(missing)} not set: MODE=mail sends from it and reads its inbox")
        raise Halted
    if mail["OPS_DEMO_SENDER"].lower() == mail["OPS_DEMO_MAILBOX"].lower():
        say("FAIL", "sender's mailbox", "OPS_DEMO_SENDER is the team's own mailbox; name a second one")
        raise Halted
    return story.MailBox(
        mail["OPS_DEMO_SENDER"],
        mail.get("OPS_DEMO_SENDER_SMTP") or mail["OPS_DEMO_REPLY_SMTP"],
        mail.get("OPS_DEMO_SENDER_IMAP") or mail["OPS_DEMO_IMAP"],
        mail.get("OPS_DEMO_SENDER_PASSWORD", ""),
        mailpit,
    )


def run(place: Place, a: argparse.Namespace) -> int:
    sending = sending_box(place) if a.mode == "mail" else None
    ready = setup(place, a.team_name, a.cmd, a.mode)
    print("", flush=True)
    bank = place.bank_client()
    story.release_holds(bank)
    told = story.Install(
        mode=a.mode,
        lead=ready.admin,
        approver=ready.approver,
        intake_workflow=ready.intake,
        document_workflow=ready.reply_document if a.mode == "mail" else ready.upload_document,
        bank=bank,
        mailbox=ready.mailbox or "",
        sending=sending,
        notice=story.LONG_NOTICE if a.long else story.NOTICE,
        wait_s=CONSOLE_WAIT_S if a.decide_in_console else WAIT_S,
        in_console=a.decide_in_console,
    )
    failed = story.walk(told)
    print(f"\n{failed} failed" if failed else "\nall steps passed", flush=True)
    print(f"Open, in the team {a.team_name}:", flush=True)
    for run_id in [r for r in (told.seen_intake, told.started) if r]:
        print(f"  {place.origin}/workflows/runs/{run_id}", flush=True)
    print(f"  {place.origin}/cases\n  {place.origin}/reviews", flush=True)
    return failed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, what in (("setup", "make what the demo lacks"), ("run", "setup, then the notice walked to its answer")):
        p = sub.add_parser(name, help=what)
        p.add_argument("--env", choices=("local", "staging"), default="local", help="whose addresses and files to use")
        p.add_argument("--team-name", default=TEAM, help=f"the demo's team, found by name (default {TEAM})")
        p.add_argument("--origin", help="the install's public address, in place of --env's")
        p.add_argument("--admin-env", type=Path, help="OPS_BOOTSTRAP_ADMIN_EMAIL and _PASSWORD")
        p.add_argument("--people", type=Path, help="where the second person's sign-in is kept")
        p.add_argument("--bank", help="the bank stand-in's https origin")
        p.add_argument("--bank-env", type=Path, help="FAKE_BANK_KEY and FAKE_BANK_WEBHOOK_SECRET")
        p.add_argument("--mail-env", type=Path, help="the OPS_DEMO_* mail settings; the environment wins over it")
        p.add_argument("--egress-range", action="append", default=[], help="a private range to allow (local proof)")
    walk = sub.choices["run"]
    walk.add_argument("--mode", choices=("upload", "mail"), default="upload", help="how the notice arrives")
    walk.add_argument("--long", action="store_true", help="the six-page notice, read in the background")
    walk.add_argument("--decide-in-console", action="store_true", help="wait for a person to decide each Human Task")
    a = ap.parse_args()
    try:
        place = place_of(a)
        if a.cmd == "run":
            return run(place, a)
        setup(place, a.team_name)
        return 0
    except Halted:
        print(f"\nthe demo is not set up: the FAIL line above names the step. Run it again: {AGAIN[a.env]}", flush=True)
        return len(team_of.FAILED)


if __name__ == "__main__":
    sys.exit(main())
