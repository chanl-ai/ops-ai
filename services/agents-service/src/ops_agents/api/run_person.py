"""The person a thread's run acts for, whichever path runs it.

A chat turn's request sets TURN_PERSON while it streams. A run of the same thread started any other way (recovered
after a restart, resumed after an approval or a budget answer, a timer) has no request: it acts for the thread's
person, its owner, or for a child thread the person its parent acted for (`startedFor`). A chat thread with neither
acts for nobody, and its calls are refused rather than made as the team (acting_for.CallPeople). An agent asked by a
scheduled run is not such a chat: it acts as that run does. Any other thread, an agent's own thread first of
all, may take turns from several people of its team: a turn acts for whoever sent it, also when it goes on
after a review, a timer or a restart (`askedBy`), and one an API key sent, or a schedule started, acts for
nobody.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import cast

from ops_service_kit.http import Json

# The agent graph a chat thread runs (chat_threads.CHAT_GRAPH).
CHAT_GRAPH = "agent_wrapper"


@dataclass(frozen=True)
class RunPerson:
    """A chat run's person; `email` None when the thread names none."""

    email: str | None
    # The chat thread the run belongs to.
    thread: str | None = None


RUN_PERSON: ContextVar[RunPerson | None] = ContextVar("ops_run_person", default=None)


def person_of_thread(row: Json) -> RunPerson | None:
    """The person a run of this thread acts for, or None for a thread that is not a chat (a workflow's runs act for
    their starter, read from the run itself)."""
    if row.get("graph") != CHAT_GRAPH:
        return None
    meta = cast(Json, row.get("meta") or {})
    started_for = str(meta.get("startedFor") or "")
    if meta.get("calledBy") and started_for.startswith("agent:"):
        # An agent asked by a run with no person (api/agent_calls.py wrote both keys; a request body cannot set
        # `calledBy`): it acts as that run does, as the agent, and not as a chat whose person was lost.
        return None
    email = str(meta.get("ownerEmail") or started_for or "")
    return RunPerson(email if "@" in email else None, str(row.get("id") or "") or None)


def asker_of_thread(row: Json) -> RunPerson | None:
    """The person the last turn of a thread that is not a chat was sent by: `askedBy`, or before any turn the
    thread's starter; for a workflow an agent runs, the person that agent's turn acted for. None when an API
    key (empty) or a schedule (`agent:<id>`) sent it, or nobody is named. Kept apart from `person_of_thread`,
    which also decides who may read a thread: a team reads these."""
    meta = cast(Json, row.get("meta") or {})
    starter = str(meta.get("startedBy") or "")
    named = meta.get("startedFor") if starter in ("agent", "workflow") else meta.get("askedBy", starter)
    email = str(named or "")
    return RunPerson(email) if "@" in email else None


def requester_in_record(row: Json) -> str:
    """Who a held change of a turn sent to an agent's own thread is asked for: the person who sent the turn, or the
    thread's owner for a scheduled one. Empty for a turn an API key sent."""
    meta = cast(Json, row.get("meta") or {})
    if str(meta.get("askedBy") or "").startswith("agent:"):
        return str(meta.get("ownerEmail") or "")
    asker = asker_of_thread(row)
    return (asker.email if asker is not None else None) or ""


def run_email() -> str | None:
    """The email of the person this run acts for, None outside a run or when it names nobody."""
    run = RUN_PERSON.get()
    return run.email if run is not None else None


@contextmanager
def running_for(row: Json) -> Generator[None]:
    person = person_of_thread(row) if row.get("graph") == CHAT_GRAPH else asker_of_thread(row)
    token = RUN_PERSON.set(person)
    try:
        yield
    finally:
        RUN_PERSON.reset(token)


@contextmanager
def asked_by(email: str) -> Generator[None]:
    """A turn with no thread (an agent's or a workflow's test, a draft's try, an eval case) acts for the person
    who asked for it. An API key or a service has no email here, and its turn acts for nobody."""
    token = RUN_PERSON.set(RunPerson(email) if "@" in email else None)
    try:
        yield
    finally:
        RUN_PERSON.reset(token)
