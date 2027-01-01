"""The words a person adds to a reply while it is written, as `thread_inbox` rows of kind `steer`. A row is `waiting`
until a run of the reply takes it, `placed` once one has, and `joined` when the model's answer to them is written, or
`refused`. `joined` and `refused` are final. Words nobody took stay `waiting` under their reply, and no later reply
reads them. No reply uses this yet.

A row belongs to one turn: the reply's first run, whichever run is writing it now (a takeover, a retry, one that goes
on after an approval). A move locks the conversation's lease, then its words. `add` locks the conversation, whose
delete and Stop wait for it, so it takes no other row: only a channel's message that is taking the same key meanwhile
can hold it up."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import ClassVar, Literal

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_agent_kernel.ports import Joined, Waiting
from ops_service_kit.http import Json
from ops_service_kit.ids import now_iso
from ops_service_kit.narrow import json_object
from ops_store import Guarantee
from ops_store.dialect import db_epoch, lock_limit, locked
from ops_store.team_scope import team_visible

from .channels import thread_inbox
from .graphs import REPLY_KINDS, graph_runs, graph_threads, mine
from .leases import check_held, thread_leases
from .tenancy import RuntimeStore

Added = Literal["stored", "repeated", "no_reply_running", "full", "too_long", "not_yours", "id_in_use"]

KIND = "steer"
_KEY = f"{KIND}:"
# How many of a person's messages one reply holds unread, and the characters of each.
MOST_WAITING = 5
MOST_CHARACTERS = 8000

# How long a call waits for each lock: a call takes two at most and must end within 2 seconds, and `release` within the
# 1 second the end of a reply waits for it (joining.RELEASE_WAIT_S).
LOCK_WAIT_S = 0.9
RELEASE_LOCK_WAIT_S = 0.4

# The moves a row makes, from one status to the next, and what a row that waits again no longer holds.
_TAKEN = ("waiting", "placed")
_READ = ("placed", "joined")
_PUT_BACK = ("placed", "waiting")
_REFUSED = ("waiting", "refused")
_NOWHERE: Json = {"place": None, "run": None}


@dataclass(frozen=True)
class ReplyRun:
    """One run of a reply, and the generation of the lease it holds on its thread."""

    thread_id: str
    run_id: str
    generation: int | None


@dataclass(frozen=True)
class _Turn:
    """What a run writes: the reply's id, the kind of the run and of the run it goes on from, and that run's input,
    empty once the reply went on after an approval, so `add` finds no person who may add to it."""

    id: str
    kind: str
    first_kind: str
    input: Json

    @property
    def takes_new_words(self) -> bool:
        """Only the run that first writes a reply takes words: one that goes on or repeats must send the requests that
        were sent. `add` stores for no other, since nobody would read them."""
        return self.kind == "input"


@dataclass(frozen=True)
class _Row:
    id: str
    payload: Json


class WaitingWords(RuntimeStore):
    # A move applies only to a row read in the status it leaves (CAS), under the lock of the lease and of the row, and
    # `add` counts under the conversation's (LOCK); each check is in the transaction of its write (TRANSACTION).
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.CAS, Guarantee.LOCK, Guarantee.TRANSACTION})

    async def add(self, thread_id: str, words_id: str, text: str, *, sender: str) -> Added:
        """Stores `text` for the reply running in the conversation, for `sender`, the signed-in caller's email. Only
        the person who owns the conversation and asked for the reply adds to it. `not_yours` is also the answer for a
        conversation that is deleted, in another workspace or team, or not there: a route answers those as it answers
        such a conversation, never with this word."""
        async with self._limited() as c:
            t = graph_threads
            q = sa.select(t.c.owner, t.c.meta).where(t.c.id == thread_id, mine(t), team_visible(t))
            thread = (await c.execute(locked(q, t))).first()
            if thread is None or json_object(thread.meta).get("hidden") or not same_person(thread.owner, sender):
                return "not_yours"
            if len(text) > MOST_CHARACTERS:
                return "too_long"
            if (stored := await self._with_key(c, thread_id, words_id)) is not None:
                kind, said = stored
                same = kind == KIND and said.get("text") == text and same_person(said.get("sender"), sender)
                return "repeated" if same else "id_in_use"
            run_id = await self._running(c, thread_id)
            if run_id is None:
                return "no_reply_running"
            turn = await self._turn(c, thread_id, run_id)
            given = json_object(turn.input.get("input"))
            asker = given.get("asker")
            if asker and not same_person(asker, sender):
                return "not_yours"
            if not turn.takes_new_words or not asker or given.get("takes_words") is not True:
                return "no_reply_running"
            if len(await self._rows(c, thread_id, turn, ("waiting", "placed"))) >= MOST_WAITING:
                return "full"
            return await self._insert(c, thread_id, words_id, text, sender=sender, turn=turn)

    async def recorded(self, run: ReplyRun) -> list[Joined]:
        """What earlier runs of the reply took, with the places. A retry is a new attempt, which gets what was read:
        what was taken and never read waits again."""
        async with self._limited() as c:
            turn = await self._turn(c, run.thread_id, run.run_id)
            if turn.first_kind == "retry":
                await self._move(c, run, turn, None, to=_PUT_BACK, said=_NOWHERE)
                taken = await self._rows(c, run.thread_id, turn, ("joined",))
            else:
                taken = await self._rows(c, run.thread_id, turn, ("placed", "joined"))
        return [Joined(r.id, str(r.payload["text"]), str(r.payload["place"])) for r in taken]

    async def waiting(self, run: ReplyRun) -> list[Waiting]:
        """What waits for the reply, oldest first; nothing for a run that takes no new words."""
        async with self._limited() as c:
            turn = await self._turn(c, run.thread_id, run.run_id)
            if not turn.takes_new_words or await self._deleted(c, run.thread_id):
                return []
            rows = await self._rows(c, run.thread_id, turn, ("waiting",))
        return [Waiting(r.id, str(r.payload["text"])) for r in rows]

    async def join(self, run: ReplyRun, ids: list[str], place: str) -> list[str]:
        """Records the waiting words of `ids` as taken by this run at `place`; returns the ids really taken."""
        async with self._limited() as c:
            turn = await self._turn(c, run.thread_id, run.run_id)
            if await self._deleted(c, run.thread_id):
                return []
            return await self._move(c, run, turn, ids, to=_TAKEN, said={"place": place, "run": run.run_id})

    async def answered(self, run: ReplyRun, ids: list[str]) -> None:
        """The answer to the request that carried the words is written: they are read, for good."""
        async with self._limited() as c:
            await self._move(c, run, await self._turn(c, run.thread_id, run.run_id), ids, to=_READ, said={})

    async def release(self, run: ReplyRun, ids: list[str]) -> None:
        """The run ended before an answer to them: taken words wait again; any other id is left as it is."""
        async with self._limited(RELEASE_LOCK_WAIT_S) as c:
            turn = await self._turn(c, run.thread_id, run.run_id)
            await self._move(c, run, turn, ids, to=_PUT_BACK, said=_NOWHERE)

    async def refuse(self, run: ReplyRun, words_id: str, reason: str) -> None:
        async with self._limited() as c:
            turn = await self._turn(c, run.thread_id, run.run_id)
            await self._move(c, run, turn, [words_id], to=_REFUSED, said={"reason": reason})

    @asynccontextmanager
    async def _limited(self, seconds: float = LOCK_WAIT_S) -> AsyncGenerator[AsyncConnection]:
        async with self.tx() as c, lock_limit(c, seconds):
            yield c

    async def _running(self, c: AsyncConnection, thread_id: str) -> str | None:
        """The run that is writing in the conversation now, on a lease its server still renews."""
        r, lease = graph_runs, thread_leases
        q = (
            sa.select(r.c.id)
            .join(lease, sa.and_(lease.c.thread_id == r.c.thread_id, lease.c.run_id == r.c.id))
            .where(r.c.thread_id == thread_id, r.c.status == "running", mine(r), team_visible(r))
            .where(lease.c.released_at.is_(None), lease.c.expires_at >= db_epoch())
        )
        return (await c.execute(q)).scalar_one_or_none()

    async def _turn(self, c: AsyncConnection, thread_id: str, run_id: str) -> _Turn:
        """The reply `run_id` writes: a run that took over goes on with the run it names in `recovers`, one that a
        person's decision resumed with the conversation's reply run before it, as the conversation is read
        (api/chat_threads.py), and a retry names its reply in `turn`. Raises for a run the conversation does not
        have."""
        r, b = graph_runs, graph_runs.alias("earlier_run")
        earlier = (
            sa.select(b.c.id)
            .where(b.c.thread_id == r.c.thread_id, b.c.tenant_id == r.c.tenant_id, b.c.team_id == r.c.team_id)
            .where(b.c.kind.in_(REPLY_KINDS))
            .where(sa.or_(b.c.created_at < r.c.created_at, sa.and_(b.c.created_at == r.c.created_at, b.c.id < r.c.id)))
            .order_by(b.c.created_at.desc(), b.c.id.desc())
            .limit(1)
            .correlate(r)
            .scalar_subquery()
        )
        resumed = sa.case((r.c.kind == "resume", earlier)).label("resumed")
        kind, at, seen, went_on = "", run_id, set[str](), False
        while True:
            q = sa.select(r.c.kind, r.c.input, resumed).where(
                r.c.id == at, r.c.thread_id == thread_id, mine(r), team_visible(r)
            )
            row = (await c.execute(q)).one()
            kind, seen, journal = kind or str(row.kind), seen | {at}, json_object(row.input)
            went_on = went_on or row.kind == "resume"
            before = journal.get("recovers") or row.resumed
            if not before or str(before) in seen:
                return _Turn(str(journal.get("turn") or at), kind, str(row.kind), {} if went_on else journal)
            at = str(before)

    async def _deleted(self, c: AsyncConnection, thread_id: str) -> bool:
        t = graph_threads
        q = sa.select(t.c.meta).where(t.c.id == thread_id, mine(t), team_visible(t))
        row = (await c.execute(q)).first()
        return row is None or bool(json_object(row.meta).get("hidden"))

    async def _with_key(self, c: AsyncConnection, thread_id: str, words_id: str) -> tuple[str, Json] | None:
        """The kind and content of the row that holds the words' key, whatever wrote it."""
        i = thread_inbox
        q = sa.select(i.c.kind, i.c.payload).where(i.c.thread_id == thread_id, i.c.message_key == _KEY + words_id)
        row = (await c.execute(q)).first()
        return None if row is None else (str(row.kind), json_object(row.payload))

    async def _rows(
        self,
        c: AsyncConnection,
        thread_id: str,
        turn: _Turn,
        statuses: Collection[str],
        ids: list[str] | None = None,
        *,
        lock: bool = False,
    ) -> list[_Row]:
        """The turn's words in `statuses`, oldest first; with `ids`, only those."""
        i = thread_inbox
        q = (
            sa.select(i.c.message_key, i.c.payload)
            .where(i.c.thread_id == thread_id, i.c.kind == KIND, i.c.status.in_(statuses), mine(i))
            .order_by(i.c.seq, i.c.message_key)
        )
        if ids is not None:
            q = q.where(i.c.message_key.in_([_KEY + n for n in ids]))
        found = (await c.execute(locked(q, i) if lock else q)).all()
        rows = [_Row(str(r.message_key).removeprefix(_KEY), json_object(r.payload)) for r in found]
        return [r for r in rows if r.payload.get("turn") == turn.id]

    async def _move(
        self,
        c: AsyncConnection,
        run: ReplyRun,
        turn: _Turn,
        ids: list[str] | None,
        *,
        to: tuple[str, str],
        said: Json,
    ) -> list[str]:
        """Moves the turn's words from the first status of `to` to the second, for the run that holds the conversation's
        lease: those of `ids`, or all with None. `said` is kept on each row. Returns the ids moved."""
        await check_held(c, run.thread_id, run.generation)
        before, after = to
        i, moved = thread_inbox, list[str]()
        for r in await self._rows(c, run.thread_id, turn, (before,), ids, lock=True):
            this = sa.and_(i.c.thread_id == run.thread_id, i.c.message_key == _KEY + r.id, i.c.status == before)
            done = await c.execute(i.update().where(this).values(status=after, payload={**r.payload, **said}))
            moved += [r.id] if done.rowcount else []
        return moved

    async def _insert(
        self, c: AsyncConnection, thread_id: str, words_id: str, text: str, *, sender: str, turn: _Turn
    ) -> Added:
        i, now = thread_inbox, now_iso()
        last = await c.execute(sa.select(sa.func.max(i.c.seq)).where(i.c.thread_id == thread_id))
        said: Json = {"text": text, "sender": sender, "turn": turn.id, "when": now}
        row = i.insert().values(
            thread_id=thread_id,
            message_key=_KEY + words_id,
            seq=int(last.scalar_one() or 0) + 1,
            kind=KIND,
            payload={**said, "place": None, "run": None, "reason": None},
            status="waiting",
            created_at=now,
        )
        try:
            async with self.attempt(c):
                await c.execute(row)
        except IntegrityError:
            # A channel's message took the key meanwhile: its delivery does not lock the conversation.
            return "id_in_use"
        return "stored"


def same_person(stored: object, person: str) -> bool:
    """Whether a stored email is the person's, compared as `ops_access.can` compares a record's owner."""
    named = str(stored or "").strip().lower()
    return bool(named) and named == person.strip().lower()
