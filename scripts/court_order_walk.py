"""Walks one court order notice through an install, from the notice to the answer in its sender's own inbox, and says at
which step it stopped. `make demo-walk` (scripts/sample_walk.py) and `make court-order-demo`
(deploy/fly/staging/mailbox_demo.py run) both call it.

`walk(story)` prints one line per step of STEPS, in that order: PASS or FAIL with the evidence, or SKIP. The first FAIL
ends the walk, so a broken part is named once and never blamed on a later step. The answer is the number of FAIL lines.
Every wait has a limit (`story.wait_s`), and a service that does not answer fails the step that needed it.

Two ways in. `mail`: the notice is emailed to the team's mailbox, read by the workflow with the Email received trigger,
and each person's answer has to arrive in the sender's INBOX. `upload`: the notice is uploaded and its read started as
the run API allows, so there is no sender to answer. `Install` is the story of a real install, over its public API.
"""

from __future__ import annotations

import hashlib
import imaplib
import os
import smtplib
import ssl
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr
from pathlib import Path
from typing import Any, Literal, NoReturn, Protocol

import httpx
from dev_egress import host_ip, private_address
from own_upload import own_upload_url
from sample_team import ROOT, Refused, Session, data, hostport
from sample_team import decide as decide_as

from ops_email.outbound import implicit_tls

STEPS = (
    "notice sent",
    "intake started",
    "document read",
    "bank lookup",
    "case per debtor",
    "human task",
    "bank hold",
    "hold at the bank",
    "reply",
)
FIXTURES = ROOT / "services" / "agents-service" / "tests" / "fixtures" / "mailbox"
NOTICE = FIXTURES / "levy_notice.pdf"
# The same notice with five pages of schedules: past documents-service's at-once limit, so it is read in the background.
LONG_NOTICE = FIXTURES / "levy_notice_long.pdf"
# The orders the notice names; each hold is placed for one of them.
NOTICE_ORDERS = ("NS-2026-GN-01187", "ON-2026-GN-04421", "MB-2026-GN-00318")
# What tells the answers apart (scripts/sample-team/workflows/levy_reply_*.json): the thank-you, the answer about a
# person whose funds are held, and any other answer, which names its person.
THANKS = "We received your notice and are working on it."
HELD = "The hold has been applied."
ENDED = ("succeeded", "failed", "cancelled")
# Where a person's run waits for a decision: on the hold, on the answer to the sender, or on who the person is.
HOLD_TASK = "review"
ANSWER_TASKS = ("ask_held", "ask_none", "ask_exempt")
FIND_TASK = "find"

Run = dict[str, Any]


@dataclass(frozen=True)
class Mail:
    """One message in the sender's INBOX."""

    sender: str
    subject: str
    text: str


class Story(Protocol):
    mode: Literal["upload", "mail"]
    # The team's mailbox: the only address an answer may come from.
    mailbox: str
    wait_s: float

    @property
    def sender(self) -> str: ...
    def send(self) -> str: ...
    def intake(self) -> Run | None: ...
    def document(self) -> Run | None: ...
    def run(self, run_id: str) -> Run: ...
    def case(self, case_id: str) -> dict[str, Any] | None: ...
    def decide(self, run_id: str, body: dict[str, Any]) -> None: ...
    def bank_account(self, account_id: str) -> dict[str, Any] | None: ...
    def inbox(self) -> list[Mail]: ...


class Stopped(Exception):
    """A step failed; the walk ends there."""


@dataclass
class Board:
    """The printed lines. Whatever goes wrong belongs to the step being walked, the first one with no line yet."""

    at: int = 0
    failed: int = 0

    def _line(self, state: str, evidence: str) -> None:
        print(f"{state:<4}  {STEPS[self.at]}: {evidence}", flush=True)
        self.at += 1

    def passed(self, evidence: str) -> None:
        self._line("PASS", evidence)

    def skipped(self, why: str) -> None:
        self._line("SKIP", why)

    def fail(self, evidence: str) -> NoReturn:
        self.failed += 1
        self._line("FAIL", evidence)
        raise Stopped

    def rest(self) -> None:
        while self.at < len(STEPS):
            self.skipped("not reached")


def output(run: Run, node: str) -> Any:
    return next((s.get("output") for s in run.get("steps") or [] if s.get("nodeId") == node), None)


def waits_at(run: Run) -> str | None:
    return (run.get("waiting") or {}).get("node")


def told(run: Run) -> str:
    """What a run says of itself, for a FAIL line."""
    where = waits_at(run)
    ended = run.get("outcome") or run.get("status")
    return f"{run.get('id')} waits at {where}" if where else f"{run.get('id')} {ended}"


def until[T](probe: Callable[[], T | None], seconds: float) -> T | None:
    """`probe()` until it answers something truthy, or None once `seconds` have passed. A service that does not answer
    is asked again within the same limit; the last refusal is raised when nothing else ever came."""
    end = time.monotonic() + seconds
    while True:
        problem: Exception | None = None
        try:
            found = probe()
        except (httpx.TransportError, Refused) as e:
            found, problem = None, e
        if found:
            return found
        if time.monotonic() >= end:
            if problem is not None:
                raise problem
            return None
        time.sleep(min(1.5, max(0.0, end - time.monotonic())))


def walk(story: Story) -> int:
    board = Board()
    try:
        _walk(story, board)
    except Stopped:
        pass
    except (Exception, SystemExit) as e:  # whatever stops a step is that step's FAIL line, never a traceback
        board.failed += 1
        board._line("FAIL", f"{type(e).__name__}: {e}"[:400])
    board.rest()
    return board.failed


def _walk(story: Story, board: Board) -> None:
    board.passed(story.send())
    doc = _started(story, board)
    people, records = _read(story, board, str(doc["id"]))
    runs = _looked_up(story, board, people)
    _cases(story, board, runs, records)
    holding = _decide_holds(story, board, runs)
    held = _held(story, board, holding)
    _at_the_bank(story, board, held)
    if story.mode == "upload":
        board.skipped("uploaded, so there is no sender to answer")
    else:
        _answered(story, board, str(doc["id"]), people)


def _started(story: Story, board: Board) -> Run:
    if story.mode == "mail":
        intake = until(story.intake, story.wait_s)
        if intake is None:
            board.fail(f"no run started within {story.wait_s:.0f} s of the notice")
    doc = until(story.document, story.wait_s)
    if story.mode == "upload":
        if doc is None:
            board.fail("the upload started no run")
        board.skipped("uploaded, so no email starts it")
        return doc
    if doc is None:
        board.fail(f"{told(story.intake() or {})}: it started no run for the attached notice")
    board.passed(f"{(story.intake() or {}).get('id')}, the notice in {doc['id']}")
    return doc


def _read(story: Story, board: Board, doc_id: str) -> tuple[list[dict[str, Any]], list[Any]]:
    """The people the notice names, each with their own run; a doubtful read is checked by a person first."""

    def children(run: Run) -> list[dict[str, Any]]:
        return (output(run, "each") or output(run, "open") or {}).get("runs") or []

    def ready() -> Run | None:
        got = story.run(doc_id)
        return got if children(got) or waits_at(got) == "check" or got["status"] in ENDED else None

    got = until(ready, story.wait_s) or story.run(doc_id)
    checked = ""
    if waits_at(got) == "check":
        story.decide(doc_id, {"decision": "approved", "reason": "Demo: the people read are right"})
        checked = ", checked by a person"
        got = until(lambda: r if children(r := story.run(doc_id)) else None, story.wait_s) or story.run(doc_id)
    records = (output(got, "read") or {}).get("records") or []
    people = children(got)
    if not records:
        board.fail(f"nothing was read from the notice: {told(got)}")
    if len(people) != len(records):
        board.fail(f"{len(records)} people read, {len(people)} of them with a run: {told(got)}")
    board.passed(f"{', '.join(str(p.get('label')) for p in people)}{checked}")
    return people, records


def _looked_up(story: Story, board: Board, people: list[dict[str, Any]]) -> list[tuple[str, Run]]:
    """Each person's run once it asks a person something or ends; one that ended with no answer from the bank fails."""

    def settled(run_id: str) -> Run | None:
        got = story.run(run_id)
        return got if waits_at(got) or got["status"] in ENDED else None

    runs: list[tuple[str, Run]] = []
    for p in people:
        rid = str(p["runId"])
        got = until(lambda rid=rid: settled(rid), story.wait_s) or story.run(rid)
        runs.append((str(p.get("label")), got))
        if got.get("outcome") == "lookup_failed" or (output(got, "search") is None and got["status"] != "succeeded"):
            board.fail(f"the bank did not answer for {p.get('label')}: {told(got)}")
    board.passed(f"{len(runs)} people looked up at the bank")
    return runs


def _case_id(run: Run) -> str | None:
    opened = output(run, "case") or output(run, "case_none") or output(run, "case_unmatched") or {}
    return opened.get("caseId")


def _cases(story: Story, board: Board, runs: list[tuple[str, Run]], records: list[Any]) -> None:
    shown: list[str] = []
    for name, run in runs:
        case_id = _case_id(run)
        case = story.case(case_id) if case_id else None
        if case is None:
            board.fail(f"no case for {name}: {told(run)}")
        shown.append(f"{case_id} {name}")
    board.passed(f"{len(shown)} of {len(records)}: {', '.join(shown)}")


def _decide_holds(story: Story, board: Board, runs: list[tuple[str, Run]]) -> list[tuple[str, str]]:
    holding: list[tuple[str, str]] = []
    others = 0
    for name, run in runs:
        rid = str(run["id"])
        node = waits_at(run)
        if node == HOLD_TASK:
            story.decide(rid, _hold_decision(run))
            holding.append((name, rid))
        elif node == FIND_TASK:
            story.decide(rid, {"decision": "not_ours", "reason": "Demo: no customer of the bank"})
            others += 1
        elif node not in ANSWER_TASKS:
            board.fail(f"{name}'s run asks a person nothing: {told(run)}")
    if not holding:
        board.fail("no run asks a person to place a hold: nothing is free on the accounts, or no customer matched")
    more = f"; {others} with no customer closed as not ours" if others else ""
    board.passed(f"hold approved for {', '.join(name for name, _ in holding)}{more}")
    return holding


def _hold_decision(run: Run) -> dict[str, Any]:
    body: dict[str, Any] = {"decision": "hold", "reason": "Demo: the hold matches the notice"}
    if output(run, "calc") is None:
        # The uploaded notice's workflow asks the person for the amount: what the notice names, up to what is free.
        account = (output(run, "accounts") or [{}])[0]
        free = float(account.get("balance") or 0) - sum(float(h["amount"]) for h in account.get("holds") or [])
        asked = float((run["input"].get("record") or {}).get("amount") or 0)
        body["inputs"] = {"amount": round(min(asked, free), 2)}
    return body


def _held(story: Story, board: Board, holding: list[tuple[str, str]]) -> list[tuple[str, list[str], str]]:
    """(person, their accounts, hold id) of each hold the bank tool answered with. The account a hold was placed on is
    masked in the run, so the bank is asked about each of the person's."""
    held: list[tuple[str, list[str], str]] = []

    def placed(run_id: str) -> Run | None:
        got = story.run(run_id)
        # A refused hold brings the run back to the same Human Task, with the bank's answer.
        refused = bool(output(got, "hold")) and waits_at(got) == HOLD_TASK
        return got if (output(got, "hold") or {}).get("id") or refused or got["status"] in ENDED else None

    for name, rid in holding:
        got = until(lambda rid=rid: placed(rid), story.wait_s) or story.run(rid)
        hold = output(got, "hold") or {}
        if not hold.get("id"):
            board.fail(f"the bank tool placed no hold for {name}: {told(got)}; it answered {hold or 'nothing'}")
        held.append((name, [str(a["id"]) for a in output(got, "accounts") or []], str(hold["id"])))
    board.passed(", ".join(f"{hold} for {name}" for name, _, hold in held))
    return held


def _at_the_bank(story: Story, board: Board, held: list[tuple[str, list[str], str]]) -> None:
    shown: list[str] = []
    for name, account_ids, hold_id in held:
        on = None
        for account_id in account_ids:
            account = story.bank_account(account_id)
            if account is None:
                board.fail(f"the bank did not answer for {account_id}")
            if hold_id in [str(h.get("id")) for h in account.get("holds") or []]:
                on = account_id
                break
        if on is None:
            where = ", ".join(account_ids) or "any account"
            board.fail(f"the bank has no hold {hold_id} on {where} of {name}, although the run says it was placed")
        shown.append(f"{hold_id} on {on}")
    board.passed(", ".join(shown))


def _answered(story: Story, board: Board, doc_id: str, people: list[dict[str, Any]]) -> None:
    ack = output(story.run(doc_id), "ack") or {}
    if ack.get("status") != "sent":
        board.fail(f"the thank-you to {story.sender} was not sent: {ack.get('reason') or told(story.run(doc_id))}")

    def asked(run_id: str) -> Run | None:
        got = story.run(run_id)
        return got if waits_at(got) in ANSWER_TASKS or got["status"] in ENDED else None

    def ended(run_id: str) -> Run | None:
        got = story.run(run_id)
        return got if got["status"] in ENDED else None

    # Each person the answers are about, and whether their run placed a hold.
    about: list[tuple[str, bool]] = []
    for p in people:
        rid, name = str(p["runId"]), str(p.get("label"))
        got = until(lambda rid=rid: asked(rid), story.wait_s) or story.run(rid)
        if waits_at(got) in ANSWER_TASKS:
            story.decide(rid, {"decision": "approved", "reason": "Demo: the reply is right"})
        got = until(lambda rid=rid: ended(rid), story.wait_s) or story.run(rid)
        if got["status"] != "succeeded":
            board.fail(f"the answer about {name} was not sent: {told(got)}")
        about.append((name, bool((output(got, "hold") or {}).get("id"))))
    want = 1 + len(people)
    box: list[Mail] = []

    def arrived() -> bool:
        box[:] = [m for m in story.inbox() if parseaddr(m.sender)[1].lower() == story.mailbox.lower()]
        return not _unanswered(box, about) and len(box) == want

    if not until(arrived, story.wait_s):
        missing = ", ".join(_unanswered(box, about))
        board.fail(
            f"the runs say every reply was sent, but {len(box)} of {want} arrived in the INBOX of {story.sender} "
            f"within {story.wait_s:.0f} s{f'; missing: {missing}' if missing else ''}"
        )
    board.passed(f"{len(box)} of {want} in the INBOX of {story.sender}, from {box[0].sender}")


def _unanswered(box: list[Mail], about: list[tuple[str, bool]]) -> list[str]:
    """What the sender was told by none of `box`: the thank-you, or the answer about a person. Matched one to one, so a
    message that came twice does not stand for one that did not come."""
    texts = [m.text for m in box]
    missing: list[str] = []
    for what, words in [("the thank-you", THANKS), *((name, HELD if held else name) for name, held in about)]:
        found = next((t for t in texts if words in t), None)
        if found is None:
            missing.append(what)
        else:
            texts.remove(found)
    return missing


# ── The story of a real install ─────────────────────────────────────────────────────────────────────────────────


@dataclass
class MailBox:
    """The notice's sender: the server it sends through and the inbox the answers have to reach. With no `password`
    the servers are the dev stack's: plain, with any address."""

    address: str
    smtp: str
    imap: str = ""
    password: str = field(default="", repr=False)
    # The dev stack sends replies to Mailpit, which stands for every outside inbox.
    mailpit: str = ""

    def send(self, message: EmailMessage) -> None:
        host, port = hostport(self.smtp)
        if not self.password:
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                smtp.send_message(message)
            return
        context = ssl.create_default_context()
        if implicit_tls(port):
            with smtplib.SMTP_SSL(host, port, timeout=30, context=context) as smtp:
                smtp.login(self.address, self.password)
                smtp.send_message(message)
            return
        with smtplib.SMTP(host, port, timeout=30) as smtp:
            smtp.starttls(context=context)
            smtp.login(self.address, self.password)
            smtp.send_message(message)

    def arrived(self, sender: str, tag: str) -> list[Mail]:
        """What came back about the notice `tag` names, read from the INBOX of `sender` alone: a copy in the mailbox
        that sent it, or in another folder, is no proof that it arrived."""
        found = self._in_mailpit(sender) if self.mailpit else self._in_inbox(tag)
        return [m for m in found if tag in m.subject]

    def _in_mailpit(self, sender: str) -> list[Mail]:
        r = httpx.get(f"{self.mailpit}/api/v1/search", params={"query": f'to:"{sender}"'}, timeout=30)
        r.raise_for_status()
        return [
            Mail(str(m["From"]["Address"]), str(m.get("Subject")), str(m.get("Snippet")))
            for m in r.json().get("messages", [])
        ]

    def _in_inbox(self, tag: str) -> list[Mail]:
        host, port = hostport(self.imap)
        out: list[Mail] = []
        with imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=30) as box:
            box.login(self.address, self.password)
            box.select("INBOX", readonly=True)
            _, ids = box.search(None, "SUBJECT", f'"{tag}"')
            for num in (ids[0] or b"").split():
                _, parts = box.fetch(num, "(BODY.PEEK[])")
                if parts and isinstance(parts[0], tuple):
                    m = message_from_bytes(bytes(parts[0][1]), policy=policy.default)
                    text = m.get_body(("plain",))
                    out.append(Mail(str(m["From"]), str(m["Subject"]), text.get_content() if text else ""))
        return out


@dataclass
class Install:
    """The story on an install, through its public API as the team's people: `lead` reads, `approver` decides."""

    mode: Literal["upload", "mail"]
    lead: Session
    approver: Session
    intake_workflow: str
    document_workflow: str
    # The bank stand-in as this machine reaches it, with its key set.
    bank: httpx.Client
    mailbox: str = ""
    sending: MailBox | None = None
    notice: Path = NOTICE
    wait_s: float = 180.0
    # A person decides each Human Task in the console, while the demo is shown.
    in_console: bool = False
    tag: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    started: str = ""
    seen_intake: str = ""

    @property
    def sender(self) -> str:
        if self.sending is None:
            return ""
        # The dev mail server takes any address, so each walk has a sender of its own.
        return self.sending.address if self.sending.password else self.sending.address.replace("@", f"+{self.tag}@", 1)

    @property
    def subject(self) -> str:
        return f"Notice of garnishment {self.tag}"

    def send(self) -> str:
        return self._email() if self.mode == "mail" else self._upload()

    def _email(self) -> str:
        assert self.sending is not None
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, self.mailbox, self.subject
        msg["Message-ID"] = make_msgid(idstring=self.tag, domain=self.sender.rpartition("@")[2])
        msg.set_content("Please find the notice of garnishment attached. Confirm to the registry within five days.")
        msg.add_attachment(
            self.notice.read_bytes(), maintype="application", subtype="pdf", filename=f"notice-{self.tag}.pdf"
        )
        self.sending.send(msg)
        return f"'{self.subject}' from {self.sender} to {self.mailbox}"

    def _upload(self) -> str:
        """The console's upload (a ticket, the bytes, then complete) under a key of this walk's own."""
        body, name = self.notice.read_bytes(), f"notice-{self.tag}.pdf"
        files = self.lead("files")
        meta = {
            "name": name,
            "size": len(body),
            "mime": "application/pdf",
            "purpose": "case_attachment",
            "digest": hashlib.sha256(body).hexdigest(),
        }
        ticket = data(
            files.post("/v1/files/uploads", json=meta, headers={"Idempotency-Key": f"court-order-{self.tag}"})
        )
        if ticket.get("uploadUrl"):
            data(files.put(own_upload_url(ticket["uploadUrl"]), headers=ticket.get("headers") or {}, content=body))
        done = data(files.post(f"/v1/files/uploads/{ticket['fileId']}/complete"))
        file_id = str((done.get("file") or done)["id"])
        # No mailbox: the workflow then answers nobody, as for any notice that did not arrive by email.
        input_ = {
            "fileId": file_id,
            "name": name,
            "from": "clerk@court.example",
            "subject": self.subject,
            "mailbox": "",
        }
        run = {"workflowId": self.document_workflow, "runKey": f"court-order-demo:{self.tag}", "input": input_}
        self.started = str(data(self.lead("agents").post("/v1/runs", json=run))["runId"])
        return f"{name} uploaded as {file_id}"

    def intake(self) -> Run | None:
        if self.seen_intake:
            return self.run(self.seen_intake)
        rows = data(self.lead("agents").get("/v1/runs", params={"workflowId": self.intake_workflow}))["data"]
        for row in rows[:20]:
            got = self.run(str(row["id"]))
            if self.tag in str(got.get("input")):
                self.seen_intake = str(got["id"])
                return got
        return None

    def document(self) -> Run | None:
        if not self.started:
            runs = (output(self.intake() or {}, "each") or {}).get("runs") or []
            self.started = str(runs[0]["runId"]) if runs else ""
        return self.run(self.started) if self.started else None

    def run(self, run_id: str) -> Run:
        return dict(data(self.lead("agents").get(f"/v1/runs/{run_id}")))

    def case(self, case_id: str) -> dict[str, Any] | None:
        r = self.lead("agents").get(f"/v1/cases/{case_id}")
        return None if r.status_code == 404 else dict(data(r))

    def decide(self, run_id: str, body: dict[str, Any]) -> None:
        if not self.in_console:
            decide_as(self.approver, run_id, body)
            return
        waited = waits_at(self.run(run_id))
        print(f"      decide '{waited}' of {run_id} in Human Tasks", flush=True)
        if not until(lambda: waits_at(self.run(run_id)) != waited, self.wait_s):
            raise TimeoutError(f"nobody decided '{waited}' of {run_id} in Human Tasks within {self.wait_s:.0f} s")

    def bank_account(self, account_id: str) -> dict[str, Any] | None:
        try:
            r = self.bank.get(f"/accounts/{account_id}")
        except httpx.TransportError:
            return None
        return dict(r.json()) if r.is_success else None

    def inbox(self) -> list[Mail]:
        assert self.sending is not None
        return self.sending.arrived(self.sender, self.tag)


# ── The bank stand-in, as this machine reaches it ───────────────────────────────────────────────────────────────

DEV_BANK = "https://api.bank.test"


class Dialled(httpx.HTTPTransport):
    """Dials one address for every request while the certificate is still checked against the name asked for: a dev
    stack's bank answers as api.bank.test on this machine's private address."""

    def __init__(self, address: str, port: int, ca: Path) -> None:
        super().__init__(verify=ssl.create_default_context(cafile=str(ca)))
        self.address, self.port = address, port

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.extensions = {**request.extensions, "sni_hostname": request.url.host}
        request.url = request.url.copy_with(host=self.address, port=self.port)
        return super().handle_request(request)


def dev_bank() -> Dialled | None:
    """How this machine reaches the dev stack's bank stand-in; None when no stack made its certificate here."""
    named = os.environ.get("OPS_FAKE_BANK_HOST", "")
    address = host_ip(named or "api.bank.test") or named or private_address()
    run_dir = Path(os.environ.get("OPS_RUN_DIR") or ROOT / ".run")
    certificate = Path(os.environ.get("OPS_EGRESS_CA_FILE") or run_dir / "fake-bank" / "bank.crt")
    if not certificate.exists():
        return None
    return Dialled(address, int(os.environ.get("OPS_FAKE_BANK_PORT", "8745")), certificate)


def release_holds(bank: httpx.Client) -> None:
    """The holds earlier walks of this notice left at the bank stand-in, released, so each matched person has money to
    hold again. It never fails the walk: a stand-in that cannot do it is named here, before the step it may break."""
    released = 0
    try:
        for order in NOTICE_ORDERS:
            r = bank.delete("/holds", params={"reason": order})
            if not r.is_success:
                print(
                    f"      the bank stand-in released no holds ({r.status_code}); deploy it from this checkout",
                    flush=True,
                )
                return
            released += int(r.json()["released"])
    except (httpx.HTTPError, ValueError, KeyError) as e:
        print(f"      the bank stand-in did not answer {bank.base_url}: {type(e).__name__}", flush=True)
        return
    if released:
        print(f"      {released} hold(s) of earlier runs released at the bank stand-in", flush=True)
