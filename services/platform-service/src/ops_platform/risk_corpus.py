"""The team corpus: one knowledge base per team that AI Risk answers from beside each project's own documents.

A team admin creates it once in Settings, AI Risk. The base is made as the person (so kb-service applies their cells,
`knowledge.create`) and the setting `riskCorpusKbId` then points the team at it. Nobody points the setting at a base
that already exists, so a base made for another purpose never becomes readable through Ask: the generic policy write
refuses the key, and a base found at the derived id is adopted only when it carries the marker this create wrote.

The base and the setting live in two services' databases with no transaction across them, so the order decides what a
failure leaves, as for a project (`risk_projects`). Every platform check comes first, then the base, then the setting:

| Case | Left behind | Answer |
|---|---|---|
| kb-service refuses (403 knowledge.create) | nothing | 403, worded for the corpus |
| kb-service does not answer (it may have acted) | nothing, once one delete lands | 503 knowledge_unavailable |
| the setting write fails after the base was made | nothing, once one delete lands | the error |
| the process stops between base and setting, or a delete fails | the base, logged | the same request id sets it |
| the corpus is set and its base is readable | the corpus | 200 with it, whatever the request id |
| the corpus is set but its base was deleted | a new base replaces the setting | 201, under a new request id |
| another admin set the corpus meanwhile | their corpus; this create's base is deleted | 200 with theirs |
| kb-service refuses the name or id, and the base there is not this create's | nothing | 409 corpus_name_taken |

kb-service records a deleted base's id as retired, so a request id is never reused for a replacement: the client makes
a new one. No other service is called while a platform transaction is open.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import Field

from ops_identity.client import ServiceCallError, ServiceUnreachable
from ops_service_kit.errors import Conflict, ServiceUnavailable, ValidationFailed
from ops_service_kit.http import In, Json, Out
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import json_object

from .as_person import BaseRead, NewBase, Person, PersonCalls
from .store.members import Actor
from .store.policies import Expect, PolicyChanged, PolicyStore
from .teams import Members

log = get_logger(__name__)

CORPUS_KEY = "riskCorpusKbId"
CORPUS_NAME = "Policy library"
# What the create writes as the base's description; a base is the team's corpus only when it carries both.
CORPUS_MARKER = "Policies and references AI Risk answers from"

CorpusState = Literal["none", "ready", "missing"]

NO_VIEW = "Your role cannot read knowledge bases (knowledge.view). Ask a team admin."
KNOWLEDGE_UNREACHABLE = "Knowledge could not be reached. Try again in a minute."
SAMPLE_CORPUS = (
    "The Policy library works on saved data only. Ask whoever runs your install to switch AI Risk to saved data."
)


class RiskCorpusIn(In):
    # One per Create click, kept by the console until a create succeeds so a retry repairs instead of making a second
    # base. kb-service takes the base id `kb_<id>` (lower case letters and digits), so the shape is fixed here.
    request_id: str = Field(pattern=r"^[a-z0-9]{20}$")


class RiskCorpus(Out):
    source: Literal["sample", "stored"]
    # The team's corpus base; None until a team admin creates it.
    kb_id: str | None
    # none: no corpus set; ready: set and readable; missing: set, but its base was deleted or the person cannot see it.
    state: CorpusState
    # Documents in the base; None when there is no readable base.
    documents: int | None


async def refuse_generic_write(actor: Actor, value: Any) -> None:
    """The guard on `PUT /v1/policies/riskCorpusKbId`: the setting has one writer, the create above, so it never holds
    a base that someone chose."""
    del actor, value
    raise ValidationFailed("The corpus is created in Settings, AI Risk.", code="policy_value")


def corpus_id(values: Json, team_id: str) -> str | None:
    """The team's corpus base id in the policy values, None when the team has set none."""
    held = json_object(values.get(CORPUS_KEY)).get(team_id)
    return held if isinstance(held, str) else None


def _unset() -> RiskCorpus:
    return RiskCorpus(source="stored", kb_id=None, state="none", documents=None)


def _ready(kb_id: str, documents: int) -> RiskCorpus:
    return RiskCorpus(source="stored", kb_id=kb_id, state="ready", documents=documents)


def _is_corpus(base: BaseRead) -> bool:
    return (base.name, base.description) == (CORPUS_NAME, CORPUS_MARKER) and base.protection is None


async def read_base(person: Person, calls: PersonCalls, kb_id: str) -> BaseRead | None:
    """The base as the person reads it (None: not there for them), worded errors for the corpus and the Ask."""
    try:
        return await calls.read_base(person, kb_id)
    except ServiceUnreachable as e:
        raise ServiceUnavailable(KNOWLEDGE_UNREACHABLE, code="knowledge_unavailable") from e
    except ServiceCallError as e:
        if e.status == 403:
            e.message = NO_VIEW
        raise


@dataclass
class TeamCorpus:
    policies: PolicyStore
    people: Members
    stored: bool

    async def held(self, actor: Actor) -> str | None:
        return corpus_id(await self.policies.values(actor.tenant_id), actor.team_id)

    async def show(self, actor: Actor, person: Person, calls_of: Callable[[], PersonCalls]) -> RiskCorpus:
        """Whether the team has a corpus and whether the person can read it. No sample install has one."""
        if not self.stored:
            return RiskCorpus(source="sample", kb_id=None, state="none", documents=None)
        kb_id = await self.held(actor)
        return _unset() if kb_id is None else await self._shown(person, calls_of(), kb_id)

    async def create(
        self, actor: Actor, person: Person, calls_of: Callable[[], PersonCalls], body: RiskCorpusIn
    ) -> tuple[int, RiskCorpus]:
        """The corpus and 201 when this call set it, 200 with the corpus that was already set."""
        if not self.stored:
            raise Conflict(SAMPLE_CORPUS, code="sample_source")
        await self.people.require_admin(actor, "team", "manage", in_team=True)
        calls = calls_of()
        held = await self.held(actor)
        if held is not None and (shown := await self._shown(person, calls, held)).state == "ready":
            return 200, shown
        derived = f"kb_{body.request_id}"
        new: NewBase = {"id": derived, "name": CORPUS_NAME, "owner": actor.user_id, "description": CORPUS_MARKER}
        try:
            await calls.make_base(person, new)
        except ServiceUnreachable as e:
            # It may have made the base before the connection broke: one delete, unless the setting points at it.
            await self._drop(actor, person, calls, derived)
            raise ServiceUnavailable(
                "The corpus was not created because Knowledge could not be reached. Try again in a minute.",
                code="knowledge_unavailable",
            ) from e
        except ServiceCallError as e:
            if e.status == 403:
                e.message = (
                    "The corpus was not created because your role cannot add knowledge bases (knowledge.create). "
                    "Ask a team admin."
                )
                raise
            if e.code == "id_retired":
                # The card answers this code with a new request id; nothing was made.
                e.message = "The Policy library was not created because a deleted one used this id. Press Create again."
                raise
            if e.status != 409:
                raise
            return await self._refused(actor, person, calls, derived, expected=held, code=e.code)
        except asyncio.CancelledError:
            # Cancelled while Knowledge was making the base, which it may have finished.
            await asyncio.shield(self._drop(actor, person, calls, derived))
            raise
        return await self._point(actor, person, calls, derived, expected=held)

    async def _refused(
        self, actor: Actor, person: Person, calls: PersonCalls, derived: str, *, expected: str | None, code: str | None
    ) -> tuple[int, RiskCorpus]:
        """kb-service refused the name or the id: a base of this create left by an interrupted attempt is repaired, a
        corpus another admin set meanwhile is returned, and anything else holding the name stays as it is."""
        found = await read_base(person, calls, derived)
        if found is not None and _is_corpus(found):
            return await self._point(actor, person, calls, derived, expected=expected)
        if (now := await self.held(actor)) is not None and now != expected:
            shown = await self._shown(person, calls, now)
            if shown.state == "ready":
                return 200, shown
        if code == "id_taken":
            # A base this person cannot see holds the id; the name is free, so the card makes a new request id.
            raise Conflict(
                "The Policy library was not created because its id is in use. Press Create again.", code="id_taken"
            )
        raise Conflict(
            "The Policy library was not created because a knowledge base named Policy library already exists in this "
            "team. "
            "Delete or rename that base in Knowledge, then try again.",
            code="corpus_name_taken",
        )

    async def _point(
        self, actor: Actor, person: Person, calls: PersonCalls, kb_id: str, *, expected: str | None
    ) -> tuple[int, RiskCorpus]:
        """Writes the setting, only when it still holds what this create saw, so two admins never both replace it."""
        try:
            await self.policies.set(
                actor.tenant_id,
                CORPUS_KEY,
                kb_id,
                by=actor.user_id,
                request_id=actor.request_id,
                team_id=actor.team_id,
                only_if=Expect(expected),
            )
        except PolicyChanged as changed:
            # Another write set it first: a create of this request id owns the base, any other admin's corpus wins.
            winner = changed.held if isinstance(changed.held, str) else None
            if winner != kb_id:
                await self._drop(actor, person, calls, kb_id)
            return 200, (_unset() if winner is None else await self._shown(person, calls, winner))
        except BaseException:
            # Cancellation too, shielded so the delete finishes: a stopped request must not leave the base.
            await asyncio.shield(self._drop(actor, person, calls, kb_id))
            raise
        # A base made a moment ago holds no document.
        return 201, _ready(kb_id, 0)

    async def _shown(self, person: Person, calls: PersonCalls, kb_id: str) -> RiskCorpus:
        base = await read_base(person, calls, kb_id)
        if base is None:
            return RiskCorpus(source="stored", kb_id=kb_id, state="missing", documents=None)
        return _ready(kb_id, base.stats.documents)

    async def _drop(self, actor: Actor, person: Person, calls: PersonCalls, kb_id: str) -> None:
        """Deletes the base, unless the team's setting now points at it."""
        try:
            if await self.held(actor) == kb_id:
                return
        except Exception as e:
            # The database that refused the setting may refuse this read too: keep the base, say so, and let the
            # caller raise its own error.
            log.warning("risk_corpus_base_left", kb_id=kb_id, error=str(e))
            return
        try:
            await calls.drop_base(person, kb_id)
        except (ServiceCallError, ServiceUnreachable) as e:
            # Left in the team's Knowledge list; a repeat with the same request id writes the setting on it.
            log.warning("risk_corpus_base_left", kb_id=kb_id, error=str(e))
