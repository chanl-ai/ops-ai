"""Whom each tool call acts for, sent to tools-service as a token platform-service signs, never as a field.

The person is the chat turn's (TURN_PERSON), or a run's starter: the email the run's first run records as
`created_by`, so a child run acts for the person who started its parent, and a held write approved by someone else
still acts for the starter. A run a schedule, mailbox, webhook or API key started has no person,
and its calls carry no token.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

import httpx

from ops_agents.activities.gateway import GatewayRefused, RunContext
from ops_engine.store import RUN_PREFIX, RunStore
from ops_identity import ACTING_FOR_HEADER, ActingForTokens, ServiceClient, service_signer
from ops_service_kit.settings import Settings

from ..store.engine import AsyncEngine, EngineTransactions
from ..store.graphs import StoredThread
from .actors import parse
from .child_runs import TURN_PERSON
from .engine_runs import first_run
from .run_person import CHAT_GRAPH, RUN_PERSON

PERSON_UNKNOWN = "this chat's person is not known, so the call was not made; ask again in a new message"


def person_of(created_by: object) -> str | None:
    """A run's starter when it is a person: their email, also when they asked through an agent, an event or a start
    form (`<email> via agent:<id>`); None for `key:<id>`, `run:<parent>` or a trigger. Read through actors.parse, the
    one reader of what `created_by` holds, so the email minted for is never the whole string."""
    who = parse(str(created_by or ""))
    return who.id if who.kind == "person" and "@" in who.id and ":" not in who.id.split("@", 1)[0] else None


class CallPeople:
    """The X-Acting-For header for a tool call: the token for the person it acts for, or none. `runs` reads a run
    (a RunStore on the request's or run's tenant), None where no engine runs are read."""

    def __init__(self, tokens: ActingForTokens, runs: Callable[[], Any] | None = None) -> None:
        self.tokens = tokens
        self.runs = runs

    @classmethod
    def on(cls, tokens: ActingForTokens, db: AsyncEngine) -> CallPeople:
        return cls(tokens, lambda: RunStore(EngineTransactions(db)))

    async def email(self, ctx: RunContext) -> str | None:
        # A chat thread's run acts for the thread's person, whoever's request runs it: a turn, a recovery after a
        # restart, or a resume after someone else approved its write.
        chat = RUN_PERSON.get()
        if chat is not None and chat.email:
            return chat.email
        turn = TURN_PERSON.get()
        if turn is not None and not turn.is_key and turn.email:
            return turn.email
        if chat is not None:
            return None
        # Only an engine run has a starter to act for; a v1 graph thread's config names its journal run (`run_…`).
        if ctx.run_id is None or not ctx.run_id.startswith(RUN_PREFIX) or self.runs is None:
            return None
        runs = self.runs()
        run = await runs.row(ctx.run_id)
        return person_of((await first_run(runs, run)).created_by) if run is not None else None

    async def for_person(self, email: str, *, tenant_id: str | None, team_id: str | None) -> dict[str, str]:
        """The header naming `email`, for an approval of a call they asked for; none without a tenant and team."""
        if not tenant_id or not team_id or "@" not in email:
            return {}
        return {ACTING_FOR_HEADER: await self.tokens.token(tenant_id=tenant_id, email=email, team_id=team_id)}

    async def headers(self, ctx: RunContext, *, tenant_id: str | None, team_id: str | None) -> dict[str, str]:
        if ctx.team_account:
            return {}
        email = await self.email(ctx)
        if email is None and RUN_PERSON.get() is not None:
            # A chat run whose person is not known never falls back to acting for nobody, which an app signed in
            # with a team account would answer as the team.
            raise GatewayRefused(PERSON_UNKNOWN, [PERSON_UNKNOWN], code="no_person")
        if email is None or not tenant_id or not team_id:
            return {}
        return {ACTING_FOR_HEADER: await self.tokens.token(tenant_id=tenant_id, email=email, team_id=team_id)}


class ThreadOwners(Protocol):
    async def thread_row(self, thread_id: str) -> StoredThread | None: ...


async def thread_person(db: AsyncEngine, threads: ThreadOwners | None, thread: str) -> str | None:
    """The person a thread or engine run acts for when its interrupt names no one: an engine run's starter, or a v1
    graph thread's last sender, else its owner. None for one no person started; the gateway then takes the
    no-person marker on an approval mint, and only then."""
    if thread.startswith(RUN_PREFIX):
        runs = RunStore(EngineTransactions(db))
        run = await runs.row(thread)
        return person_of((await first_run(runs, run)).created_by) if run is not None else None
    row = await threads.thread_row(thread) if threads is not None else None
    if row is None:
        return None
    # The person the waiting turn acts for (run_person.asker_of_thread), so its approval names the same one.
    asked = row.meta_object().get("askedBy") if row.graph != CHAT_GRAPH else None
    named = str((row.owner if asked is None else asked) or "")
    return named if "@" in named else None


def acting_for_tokens(settings: Settings, http: httpx.AsyncClient) -> ActingForTokens:
    """Minted by platform-service on a platform stack; signed with this service's own key in dev, which only a
    service built for dev accepts."""
    if settings.auth_mode != "platform":
        return ActingForTokens.for_dev(service_signer(settings), service="agents")
    internal = settings.endpoint("platform_internal").base
    del http
    platform = httpx.AsyncClient(base_url=internal, timeout=10)
    return ActingForTokens.from_platform(
        ServiceClient.for_settings(settings, platform, service="agents", audience="platform")
    )
