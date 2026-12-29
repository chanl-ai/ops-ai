"""The Email received trigger: a live workflow version whose trigger node is `ops.trigger.email` watches one
folder of one team mailbox, and each new message that matches its filters starts one run through `start_run`.

The trigger node in the live version is the binding. Going live already takes a publish request, so binding a mailbox
is decided there. A mailbox (connected on Channels > Email, `store/mailboxes.py`) belongs to one team of one tenant.
Only a workflow that team owns, in that tenant, binds it, and the publisher needs `deployments.create` in the team
(the workflow is put on a channel); the listener checks the same rule again before it reads, for a version that went
live before it held. The poll acts for no person: it was authorised when the version went live, and each run it
starts is recorded as started by `trigger:email:<mailbox>`. A paused mailbox is not read.
"""

from __future__ import annotations

import asyncio
import binascii
import contextlib
import dataclasses
import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

import httpx

from ops_access import can
from ops_email import (
    CursorRefusedError,
    EmailFilter,
    InboundAttachment,
    InboundMessage,
    MailboxRefusedError,
    MailSource,
    drain,
)
from ops_engine.store import DefinitionRow, DefinitionStore, RunRow, RunStore
from ops_files_client import FilesClient, FilesRefused
from ops_service_kit.errors import Conflict, NotFound, Unprocessable
from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger
from ops_store import background, isolation
from ops_store.retry import try_again

from ..store.background import BackgroundJobs
from ..store.engine import AsyncEngine, DatabaseUnreachable, EngineTransactions
from ..store.leases import LeaseHeldError, Leases
from ..store.mailboxes import MailboxRow, MailboxStore
from ..store.poll_cursors import PollCursor, PollCursors
from ..store.tenancy import MAIL_LISTENER
from ..store.trigger_events import KEEP_SET_ASIDE_DAYS, SET_ASIDE_AFTER, Outcome, TriggerEvent, TriggerEvents
from .auth import Principal, caller_of
from .engine_runs import start_run
from .mailbox_gateway import is_idle

log = get_logger("ops_agents.api.email_trigger")
# The reader for one folder of one mailbox.
SourceFor = Callable[[MailboxRow, str], MailSource]
# A binding's poll lease is a thread lease with no thread: the sweeper leaves these alone.
POLL_LEASE_PREFIX = "poll_"

EMAIL_TRIGGER = "ops.trigger.email"
# Characters an email's text keeps in its Files name; anything else (a colon, a slash, a control character) is a space.
_UNSAFE_NAME = re.compile(r"[^\w .,()&'@+-]+")
BODY_NAME_CHARS = 100


def body_file_name(subject: str | None, sender: str | None) -> str:
    """The name Files shows for an email's text: its subject, else who sent it, so one email's text is told from
    another's in a list."""

    def safe(text: str | None) -> str:
        return " ".join(_UNSAFE_NAME.sub(" ", text or "").split())[:BODY_NAME_CHARS].strip(" .")

    named = safe(subject) or (f"Email from {who}" if (who := safe(sender)) else "Email")
    return f"{named}.txt"


@dataclass(frozen=True)
class EmailBinding:
    mailbox: str
    folder: str
    filter: EmailFilter
    # Runs the trigger may start in a UTC day; None for no cap.
    daily_cap: int | None = None


def binding_of(definition: Json | None) -> EmailBinding | None:
    """The definition's email trigger, or None when it starts some other way."""
    nodes = cast(list[Json], (definition or {}).get("nodes") or [])
    for node in nodes:
        if node.get("type") == EMAIL_TRIGGER:
            p = cast(Json, node.get("parameters") or {})
            return EmailBinding(
                mailbox=str(p.get("mailbox") or ""),
                folder=str(p.get("folder") or "inbox"),
                filter=EmailFilter(
                    from_contains=str(p.get("fromContains") or ""),
                    subject_contains=str(p.get("subjectContains") or ""),
                    has_attachment=bool(p.get("hasAttachment")),
                ),
                daily_cap=int(cast(str | int | float, p["dailyCap"])) if p.get("dailyCap") else None,
            )
    return None


async def bindable(mailboxes: MailboxStore, row: DefinitionRow, address: str) -> tuple[MailboxRow | None, str | None]:
    """The mailbox a stored version may watch, or None with the reason: the workflow must belong to a team, in the
    mailbox's tenant, and that team must own the mailbox. A workflow no team owns is seen by every team, so it would
    hand one team's mail to all of them."""
    team = row.team_id
    if not team:
        return None, "An Email received trigger reads a team's mailbox, so the workflow must belong to a team."
    mailbox = await mailboxes.by_address(row.tenant_id, address)
    if mailbox is None:
        return None, f"{address or 'No mailbox'} is not a mailbox connected on Channels > Email."
    if mailbox.team_id != team:
        return None, f"{mailbox.address} is {mailbox.team_id}'s mailbox; a workflow {team} owns cannot watch it."
    return mailbox, None


async def require_binding(mailboxes: MailboxStore, me: Principal, row: DefinitionRow) -> None:
    """Refuses to take a version live whose email trigger the publisher may not bind. A no-op for other triggers."""
    binding = binding_of(row.definition)
    if binding is None or not binding.mailbox:
        # No mailbox named: the trigger reads no mail, so there is nothing to authorise until one is set.
        return
    mailbox, why = await bindable(mailboxes, row, binding.mailbox)
    if mailbox is None:
        code = "email_trigger_needs_team" if not row.team_id else "mailbox_not_offered"
        raise Unprocessable(str(why), code=code, details={"field": "mailbox"})
    can(caller_of(me), "deployments", "create", team=mailbox.team_id, what=f"a watch on {mailbox.address}")


# files-service answers that will not change on a retry: the attachment is over the purpose's size limit, of a type the
# purpose does not allow, or refused for another reason. Read again, the message would fail the same way and block the
# mailbox behind it. Any 4xx but the retryable ones is a refusal, so a status added to files-service later cannot
# stall a mailbox. Retryable: 401 and 403 are this service's own token refused, which a fix gets past; 409 and 423 are
# the same upload in flight from another workflow on the mailbox (one idempotency key), which the next read replays.
REFUSED_FOR_GOOD = {413: "too_large", 415: "type_not_allowed"}
RETRYABLE_4XX = {401, 403, 408, 409, 423, 429}


def refusal(status: int) -> str | None:
    """Why files-service will never store the attachment, or None when a later read may succeed."""
    if status in REFUSED_FOR_GOOD:
        return REFUSED_FOR_GOOD[status]
    return "refused" if 400 <= status < 500 and status not in RETRYABLE_4XX else None


def run_key(fingerprint: str) -> str:
    """The run key for one message, from `InboundMessage.fingerprint`: equal for every delivery of the message, so
    `engine_runs`' unique key refuses a second run, and different for another message reusing its Message-ID."""
    return "email:" + hashlib.sha256(fingerprint.encode()).hexdigest()[:40]


def event_key(msg: InboundMessage) -> str:
    """The message's run key, or, for text that cannot be encoded (a provider's lone surrogate), a key from its escaped
    form: such a message never starts a run, but its failed reads are still counted and it is set aside."""
    try:
        return run_key(msg.fingerprint)
    except UnicodeEncodeError:
        return "email:" + hashlib.sha256(json.dumps(dataclasses.asdict(msg)).encode()).hexdigest()[:40]


def outage(e: Exception) -> bool:
    """An error no one message causes: files-service or the database out of reach, a database that let another save go
    first, or files-service refusing this service's own token.
    It holds every message alike, so it is retried for as long as it lasts and never sets a message aside."""
    if isinstance(e, FilesRefused):
        return e.status >= 500 or e.status in (401, 403, 408, 429)
    return isinstance(e, (httpx.TransportError, OSError, *DatabaseUnreachable)) or try_again(e)


def kept(msg: InboundMessage) -> str:
    """A message as read, for Run again: the parsed message, so no mailbox is read again and no provider's parser is
    needed to start it."""
    return json.dumps(dataclasses.asdict(msg))


def message_of(item: str) -> InboundMessage:
    d = json.loads(item)
    return InboundMessage(
        **(
            d
            | {
                "references": tuple(d["references"]),
                "attachments": tuple(InboundAttachment(**a) for a in d["attachments"]),
            }
        )
    )


@dataclass
class PollResult:
    workflow_id: str
    started: list[str] = field(default_factory=list[str])
    skipped: int = 0
    first_sync: bool = False
    busy: bool = False
    # The mailbox was paused, removed or changed after the binding was read; nothing was read.
    stale: bool = False


@dataclass(frozen=True)
class Target:
    """The workflow version an email starts and the team its run, files and trigger events belong to: the mailbox's
    team for mail read from a mailbox, the person's team for a test email."""

    row: DefinitionRow
    binding: EmailBinding
    team: str

    @property
    def tenant(self) -> str:
        return self.row.tenant_id

    @property
    def workflow(self) -> str:
        return self.row.workflow_id


@dataclass(frozen=True)
class Bound:
    """A live version's email trigger with the mailbox record it may read."""

    row: DefinitionRow
    binding: EmailBinding
    mailbox: MailboxRow

    @property
    def tenant(self) -> str:
        return self.row.tenant_id

    @property
    def workflow(self) -> str:
        return self.row.workflow_id

    @property
    def target(self) -> Target:
        return Target(self.row, self.binding, self.mailbox.team_id)


@dataclass(frozen=True)
class Started:
    """What `EmailStarts.start` did: the run (None when the daily cap held the message back) and whether this call
    created it."""

    run: RunRow | None
    created: bool


class EmailStarts:
    """One email message to one run: the attachments and the text stored in Files, the closed EMAIL input built, the
    run started under the message's run key, and a trigger event recorded. The mailbox listener calls it for each new
    message and the test email composer for the message a person writes, so both runs get the same input and
    take the same steps; only who started it differs."""

    def __init__(self, db: AsyncEngine, files: FilesClient) -> None:
        # The mail listener's job log, set by the listener; a test email from a person logs none.
        self.jobs: BackgroundJobs | None = None
        self.db = db
        self.files = files
        self.events = TriggerEvents(db)
        # Settings.email_fault_fail_subject, set by the mail listener in dev and test only.
        self.fail_subject: str | None = None

    async def start(
        self,
        b: Target,
        msg: InboundMessage,
        *,
        mode: Literal["live", "test"] = "live",
        by: str | None = None,
        via: str | None = None,
    ) -> Started:
        """Stores the attachments in Files, then starts the run. `by` is the person who wrote a test email and `via`
        what they wrote it in; mail read from a mailbox is started by `trigger:email:<mailbox>`."""
        if self.fail_subject and self.fail_subject in msg.subject:
            raise RuntimeError(f"email_fault_fail_subject: the start of {msg.key} fails on purpose")
        key = run_key(msg.fingerprint)
        runs = RunStore(EngineTransactions(self.db))
        if (existing := await runs.by_key(b.workflow, key)) is not None:
            # A redelivery: its run exists, and its attachments are already in Files.
            await self.record(b, msg, "duplicate", run_id=existing.id)
            return Started(existing, False)
        cap = b.binding.daily_cap
        # One poller per binding holds its lease, so counting then starting cannot let two runs past the cap.
        if cap is not None and await self.events.started_since(b.workflow, today()) >= cap:
            log.info("email_daily_cap", workflow=b.workflow, cap=cap)
            await self.record(b, msg, "daily_cap", detail={"dailyCap": cap})
            return Started(None, False)
        team = b.team
        sender = by or f"trigger:email:{b.binding.mailbox}"
        attachments: list[Json] = []
        # Attachments not stored, with why: the run says what it did not get instead of the pass failing on them.
        skipped: list[Json] = []
        for i, a in enumerate(msg.attachments):
            try:
                data = a.data()
            except binascii.Error:
                log.warning("email_attachment_unreadable", workflow=b.workflow, name=a.name)
                skipped.append(
                    {"name": a.name, "reason": "unreadable", "message": "The attachment could not be decoded."}
                )
                continue
            try:
                stored = await self.files.write(
                    b.tenant,
                    team,
                    data,
                    name=a.name,
                    mime=a.mime or "application/octet-stream",
                    purpose="case_attachment",
                    uploaded_by=sender,
                    idempotency_key=f"{key}:{i}",
                )
            except FilesRefused as e:
                if (reason := refusal(e.status)) is None:
                    raise  # files-service down or this service's token refused: read the message again later
                log.info("email_attachment_refused", workflow=b.workflow, name=a.name, status=e.status, code=e.code)
                skipped.append({"name": a.name, "reason": reason, "message": e.message})
                continue
            attachments.append(
                {"fileId": stored.file.id, "name": a.name, "mime": stored.file.mime, "size": stored.file.size}
            )
        # The text as a file too, so a workflow reads a body-only email through Extract from file like an attachment,
        # with places and corrections; the plain body stays on the input for workflows that use it.
        body_file: Json | None = None
        body_name = body_file_name(msg.subject, msg.sender)
        if msg.body and msg.body.strip():
            try:
                stored = await self.files.write(
                    b.tenant,
                    team,
                    msg.body.encode("utf-8"),
                    name=body_name,
                    mime="text/plain",
                    purpose="email_body",
                    uploaded_by=sender,
                    idempotency_key=f"{key}:body",
                )
            except FilesRefused as e:
                if (reason := refusal(e.status)) is None:
                    raise
                skipped.append({"name": body_name, "reason": reason, "message": e.message})
            else:
                body_file = {
                    "fileId": stored.file.id,
                    "name": body_name,
                    "mime": stored.file.mime,
                    "size": stored.file.size,
                }
        envelope = {
            "messageId": msg.key,
            "from": msg.sender,
            "subject": msg.subject,
            "body": msg.body,
            "receivedAt": msg.received_at,
            "mailbox": b.binding.mailbox,
            "folder": b.binding.folder,
            "attachments": attachments,
            "bodyFile": body_file,
            "skipped": skipped,
        }
        run, created = await start_run(
            runs, b.row, team_id=team, mode=mode, input=envelope, run_key=key, created_by=sender, started_via=via
        )
        if created:
            log.info("email_run_started", workflow=b.workflow, run=run.id, message=msg.key, via=via)
            if self.jobs is not None:
                name = b.row.name or "a workflow"
                summary = f"Started {name} from a new email"
                await self.jobs.record("mail_listener", summary, "done", team_id=team)
        await self.record(b, msg, "started" if created else "duplicate", run_id=run.id)
        return Started(run, created)

    async def record(
        self,
        b: Target,
        msg: InboundMessage,
        outcome: Outcome,
        *,
        run_id: str | None = None,
        detail: Json | None = None,
        item: str | None = None,
    ) -> None:
        await self.events.add(
            TriggerEvent(
                team_id=b.team,
                workflow_id=b.workflow,
                source=f"email:{b.binding.mailbox}",
                event_key=event_key(msg),
                sender=msg.sender,
                subject=msg.subject,
                received_at=msg.received_at,
                outcome=outcome,
                run_id=run_id,
                detail=detail,
                item=item,
            )
        )


class EmailTriggers:
    """The mailbox listener: reads every bound mailbox and starts a run per new matching message. One call of
    `poll_all` is one pass; the worker repeats it every `Settings.email_poll_seconds`."""

    # The lease's run id: every poller of a binding uses it, so the lease, not the id, says who polls.
    LEASE_RUN = "email-poll"

    def __init__(
        self,
        db: AsyncEngine,
        sources: SourceFor,
        files: FilesClient,
        leases: Leases,
        *,
        idle_seconds: float = 25.0,
        refused_seconds: float = 900.0,
    ) -> None:
        """`sources` gives the reader for one folder of one mailbox record: the dev folder, or the gateway source
        (`mailbox_gateway.py`) for a mailbox tools-service reads. `idle_seconds` is one IDLE's longest wait,
        `refused_seconds` how long a mailbox whose setup was refused is left alone."""
        self.db = db
        self.sources = sources
        self.files = files
        self.leases = leases
        self.idle_seconds = idle_seconds
        self.refused_seconds = refused_seconds
        self.cursors = PollCursors(db)
        # When each binding last dropped its set-aside messages past KEEP_SET_ASIDE_DAYS; once an hour is enough.
        self._forgot: dict[str, float] = {}
        self.events = TriggerEvents(db)
        self.mailboxes = MailboxStore(db)
        # The mail listener's heartbeat; the worker sets it and the job log on `starts`, tests leave them off.
        self.beat: background.Beat | None = None
        self.starts = EmailStarts(db, files)
        # Mailboxes whose own setup tools-service refused (MailboxRefusedError), by (tenant, mailbox id), with the
        # record's updated_at and the time then. One is read again when a person changes it on Channels > Email, or
        # after `refused_seconds`: a replaced secret or an allowed host does not change the record. The wait is long
        # because a mail server may lock an account that keeps sending a wrong password.
        self._refused: dict[tuple[str, str], tuple[str, float]] = {}

    def _refuse(self, b: Bound, e: MailboxRefusedError) -> None:
        self._refused[(b.tenant, b.mailbox.id)] = (b.mailbox.updated_at, time.monotonic())
        log.warning("mailbox_refused", workflow=b.workflow, mailbox=b.mailbox.address, reason=str(e))

    def _left_alone(self, b: Bound) -> bool:
        """Whether the mailbox was refused as it is now, too short a time ago to ask again."""
        changed, at = self._refused.get((b.tenant, b.mailbox.id), (None, 0.0))
        return changed == b.mailbox.updated_at and time.monotonic() - at < self.refused_seconds

    async def bindings(self) -> list[Bound]:
        """Every live version's email trigger whose mailbox it may read, in every tenant. A paused mailbox is left
        out: nothing reads it until it resumes."""
        out: list[Bound] = []
        for row in await DefinitionStore(EngineTransactions(self.db)).live_everywhere():
            binding = binding_of(row.definition)
            if binding is None or not binding.mailbox:
                continue
            mailbox, why = await bindable(self.mailboxes, row, binding.mailbox)
            if mailbox is None:
                log.warning("email_binding_refused", workflow=row.workflow_id, mailbox=binding.mailbox, reason=why)
                continue
            bound = Bound(row, binding, mailbox)
            if mailbox.paused or self._left_alone(bound):
                continue
            out.append(bound)
        return out

    def source(self, b: Bound) -> MailSource:
        return self.sources(b.mailbox, b.binding.folder)

    async def poll_all(self) -> list[PollResult]:
        out: list[PollResult] = []
        for b in await self.bindings():
            if self._left_alone(b):  # Refused in this pass, through another workflow on the same mailbox.
                continue
            with isolation.tenant_wide(MAIL_LISTENER, tenant_id=b.tenant):
                # One failing mailbox must not stop the others; its cursor stayed, so its next pass retries.
                try:
                    out.append(await self.poll(b))
                except MailboxRefusedError as e:
                    self._refuse(b, e)
                except Exception as e:
                    log.exception("email_poll_failed", workflow=b.workflow, error=type(e).__name__)
        return out

    async def run_forever(self, stop: asyncio.Event, every: float) -> None:
        """A poll of every binding each `every` seconds, and beside it one IDLE task per binding whose mailbox can
        wait for new mail (IMAP): mail there starts its run within seconds, and the poll still reads it when IDLE
        fails or the server has none."""
        idlers: dict[str, asyncio.Task[None]] = {}
        try:
            while not stop.is_set():
                try:
                    results = await self.poll_all()
                    if self.beat is not None:
                        done = sum(len(r.started) for r in results)
                        await self.beat.ok(done, waiting=len(results), next_in=every)
                    live: set[str] = set()
                    for b in await self.bindings():
                        if not is_idle(self.source(b)):
                            continue
                        key = f"{b.tenant}:{b.workflow}:{b.row.version}:{b.mailbox.id}:{b.mailbox.updated_at}"
                        live.add(key)
                        if key not in idlers or idlers[key].done():
                            idlers[key] = asyncio.create_task(self.idle_forever(b, stop, every))
                    for key in set(idlers) - live:
                        idlers.pop(key).cancel()
                except Exception as e:  # The bindings could not be read; the next pass tries again.
                    log.exception("email_bindings_failed", error=type(e).__name__)
                    if self.beat is not None:
                        await self.beat.failed(e, next_in=every)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), every)
        finally:
            for task in idlers.values():
                task.cancel()

    async def idle_forever(self, b: Bound, stop: asyncio.Event, every: float) -> None:
        """Waits on the binding's mailbox by IDLE and polls it as soon as mail arrives."""
        source = self.source(b)
        if not is_idle(source):
            return
        here = (b.binding.mailbox.lower(), b.binding.folder.lower())
        with isolation.tenant_wide(MAIL_LISTENER, tenant_id=b.tenant):
            while not stop.is_set():
                at = await self.cursors.get(f"email:{b.workflow}")
                if at is None or (at.source.lower(), at.folder.lower()) != here:
                    await _pause(stop, every)  # the poll takes the first cursor
                    continue
                try:
                    changed = await source.wait(at.cursor, self.idle_seconds)
                    if not changed:
                        continue
                    polled = await self.poll(b)
                    if polled.stale:
                        return  # the next binding pass starts a task for the mailbox as it is now, if it runs
                    if polled.busy:
                        await _pause(stop, 1.0)
                except asyncio.CancelledError:
                    raise
                except MailboxRefusedError as e:
                    # The poll stops reading it too; the next binding passes leave it out for a while.
                    self._refuse(b, e)
                    return
                except Exception as e:
                    log.warning("email_idle_failed", workflow=b.workflow, error=type(e).__name__)
                    await _pause(stop, every)

    async def poll(self, b: Bound) -> PollResult:
        """One pass over one binding, under the binding's lease so two workers never read it at once. The mailbox is
        read again first: an IDLE task holds the binding it started with, and mail landing just after a pause would
        otherwise start a run before the next binding pass drops that task."""
        result = PollResult(b.workflow)
        lease = POLL_LEASE_PREFIX + hashlib.sha256(f"{b.tenant}:{b.workflow}".encode()).hexdigest()[:32]
        try:
            await self.leases.acquire(lease, self.LEASE_RUN)
        except LeaseHeldError:
            result.busy = True
            return result
        try:
            now = await self.mailboxes.get(b.mailbox.id)
            if now is None or now.paused or now.updated_at != b.mailbox.updated_at:
                result.stale = True
                return result
            await self._poll(b, result)
        finally:
            await self.leases.release(lease, self.LEASE_RUN)
        return result

    async def _poll(self, b: Bound, result: PollResult) -> None:
        binding_id = f"email:{b.workflow}"
        if time.monotonic() - self._forgot.get(binding_id, -3600.0) >= 3600:
            cutoff = datetime.now(UTC) - timedelta(days=KEEP_SET_ASIDE_DAYS)
            await self.events.forget_before(b.workflow, cutoff.isoformat())
            self._forgot[binding_id] = time.monotonic()
        source = self.source(b)
        at = await self.cursors.get(binding_id)
        here = (b.binding.mailbox.lower(), b.binding.folder.lower())
        if at is None or (at.source.lower(), at.folder.lower()) != here:
            # First pass on this mailbox folder: mail already there is history, not new work. Take the cursor at the
            # folder's end without reading it; what arrives after starts runs.
            cursor = await source.cursor_now()
            result.first_sync = True
        else:

            async def handle(item: Json) -> None:
                msg = source.parse(item)
                if msg.removed:
                    result.skipped += 1
                    return
                if (failed := b.binding.filter.failed(msg)) is not None:
                    result.skipped += 1
                    await self._record(b, msg, "filtered", detail={"failed": failed})
                    return
                try:
                    run_id = await self._start(b, msg)
                except Exception as e:
                    # A failure the message itself causes is tried on the next reads, then set aside so the mail
                    # behind it is read; until then the cursor stays before it. A later message failing keeps the
                    # cursor before this one too, so a set-aside message is read again and passed over.
                    if outage(e):
                        raise
                    failed, aside = await self.events.failures(b.workflow, event_key(msg))
                    if not aside and not await self._failed(b, msg, e, failed + 1):
                        raise
                    result.skipped += 1
                    return
                if run_id:
                    result.started.append(run_id)

            try:
                cursor, _ = await drain(source, at.cursor, handle)
            except CursorRefusedError:
                # Start again at the folder's end rather than fail every poll from now on, and say so: the mail that
                # arrived since the last read is not read, and a person has to look at the mailbox for it.
                log.warning("mailbox_cursor_reset", workflow=b.workflow, mailbox=b.binding.mailbox)
                cursor = await source.cursor_now()
                await self._skipped_since_last_read(b)
        await self.cursors.save(binding_id, PollCursor(b.binding.mailbox, b.binding.folder, cursor))

    async def _failed(self, b: Bound, msg: InboundMessage, e: Exception, n: int) -> bool:
        """Records failed read `n` of the message; True when that was its last and it is set aside."""
        reason = f"{type(e).__name__}: {str(e)[:300]}"
        log.warning("email_start_failed", workflow=b.workflow, message=msg.key, attempt=n, error=type(e).__name__)
        if n < SET_ASIDE_AFTER:
            await self._record(b, msg, "start_failed", detail={"reason": reason, "attempt": n})
            return False
        detail: Json = {
            "reason": reason,
            "message": f"This email was set aside after {n} failed reads, so the mail after it is read. Run it again "
            "once the cause is fixed.",
        }
        await self.starts.record(b.target, msg, "set_aside", detail=detail, item=kept(msg))
        return True

    async def _start(self, b: Bound, msg: InboundMessage) -> str | None:
        """Starts the run for one new message. Returns the run id when this call created it."""
        started = await self.starts.start(b.target, msg)
        return started.run.id if started.run is not None and started.created else None

    async def _record(
        self,
        b: Bound,
        msg: InboundMessage,
        outcome: Outcome,
        *,
        run_id: str | None = None,
        detail: Json | None = None,
    ) -> None:
        await self.starts.record(b.target, msg, outcome, run_id=run_id, detail=detail)

    async def _skipped_since_last_read(self, b: Bound) -> None:
        """A row on the workflow's trigger list and on Activity: the mailbox refused where reading had got to, so mail
        that arrived since the last read was skipped and reading starts again from now."""
        at = datetime.now(UTC).isoformat()
        await self.events.add(
            TriggerEvent(
                team_id=b.mailbox.team_id,
                workflow_id=b.workflow,
                source=f"email:{b.binding.mailbox}",
                event_key=f"cursor_reset:{at}",
                sender=b.binding.mailbox,
                subject="Mail since the last read was skipped",
                received_at=at,
                outcome="cursor_reset",
                detail={
                    "message": "The mailbox no longer accepts where reading had got to, so mail that arrived since "
                    "the last read was not read. Reading starts again from now. Check the mailbox for mail that "
                    "needs a run."
                },
            )
        )


async def run_again(db: AsyncEngine, files: FilesClient, event_id: str, *, by: str) -> Started:
    """Starts a set-aside message's run on its workflow's live version, under the message's run key, as `by`; its kept
    copy is dropped once the run exists. A failure is raised as it happened and the copy stays for another try."""
    events = TriggerEvents(db)
    row = await events.set_aside(event_id)
    if row is None:
        raise NotFound(f"Set-aside email {event_id}")
    stored = await DefinitionStore(EngineTransactions(db)).live(str(row["workflow_id"]))
    binding = binding_of(stored.definition) if stored is not None else None
    if stored is None or binding is None:
        raise Conflict(
            "This workflow no longer starts from email, so the email cannot run.", code="not_email_triggered"
        )
    target = Target(stored, binding, str(row["team_id"]))
    started = await EmailStarts(db, files).start(target, message_of(str(row["item"])), by=by, via="start:email")
    if started.run is not None:
        await events.forget(event_id)
    return started


def today() -> str:
    """The start of the current UTC day, comparable with the stored ISO times."""
    return datetime.now(UTC).date().isoformat()


async def _pause(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)
