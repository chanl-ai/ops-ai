"""platform-service's calls to kb-service and agents-service made as the person who asked, for saved risk projects.

The person's own sign-in and the team the platform resolved for the request (never the raw header, which a person
with one team does not send) are forwarded, so the callee decides as that person: their team, their cells, the
readable check. The service token rides beside them in `X-Service-Authorization`, with no scopes; neither callee reads
it on these routes, so it decides nothing. Sign-in tokens name kb and agents as audiences (`platform_audiences`), so
the forwarded sign-in is valid there.

A write is never tried again (`ServiceClient`), since the callee may have acted. The subject read makes one attempt
with the wait `risk_subject_read_timeout_s`, so a slow agents-service delays a hub by at most that. The Ask makes one
attempt with the wait `risk_answer_timeout_s`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict

from pydantic import BaseModel, ConfigDict, JsonValue
from pydantic.alias_generators import to_camel

from ops_identity import ServiceClient
from ops_identity.client import ServiceCallError, ServiceUnreachable, segment
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_object
from ops_service_kit.settings import Settings

SubjectKind = Literal["agent", "workflow"]


@dataclass(frozen=True)
class Person:
    """Who a call is made as: their own `Authorization` header, and the tenant and team the request acts in."""

    authorization: str
    tenant_id: str
    team_id: str


@dataclass(frozen=True)
class SubjectRead:
    """What agents-service said of a subject: its name when found; `removed` only on a not-found."""

    name: str | None
    removed: bool


class Acting(TypedDict):
    """The keyword arguments that make a `ServiceClient` call as a person."""

    headers: dict[str, str]
    tenant: str
    team: str
    token_header: str


class BasePrincipal(TypedDict):
    id: str
    level: str


class BaseMembers(TypedDict):
    mode: str
    principals: list[BasePrincipal]


class BaseAccess(TypedDict):
    members: BaseMembers


class NewBase(TypedDict):
    """The body of kb-service's create, as the Risk area writes it."""

    id: str
    name: str
    owner: str
    description: str
    # Named: only the people listed reach the project's documents (kb-service's access.members).
    access: NotRequired[BaseAccess]
    # `risk`: AI Risk managers read the base without being listed.
    app: NotRequired[str]


class _Reply(BaseModel):
    """A callee's reply as far as this service reads it: a field the callee adds later is not an error here."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore", frozen=True)


class BaseStats(_Reply):
    documents: int = 0


class BaseRead(_Reply):
    """One knowledge base as kb-service shows it to the person."""

    id: str
    name: str
    description: str | None = None
    owner: str | None = None
    # Set on a base the product made for itself and keeps out of a team's own list.
    protection: JsonValue = None
    stats: BaseStats = BaseStats()


class KbCitation(_Reply):
    n: int
    kb_id: str
    document_id: str
    title: str
    section: str
    page: int | None = None
    piece_number: int | None = None
    version: str
    snippet: str


class KbAnswer(_Reply):
    """kb-service's one answer over one or two bases."""

    id: str
    question: str
    answer: str
    citations: list[KbCitation]
    # The bases it read, in the order asked: a further base the person may not read, or one deleted, is left out.
    read: list[str]
    no_answer: bool | None = None
    shape: str
    answer_skipped: str | None = None


@dataclass(frozen=True)
class DocumentsRead:
    """A base's documents as kb-service lists them to the person. `rows` is None when it would not list them:
    `refused` (no knowledge view in the team), `deleted` (no such base) or `too_many` (more than the cap)."""

    rows: list[Json] | None
    outcome: Literal["listed", "refused", "deleted", "too_many"]


DOCUMENTS_PAGE = 100


class SubjectQuery(TypedDict, total=False):
    """The query agents-service's agent and workflow lists take, as `subjects` sends it."""

    page: int
    pageSize: int
    ids: list[str]
    search: str


@dataclass
class PersonCalls:
    kb: ServiceClient
    agents: ServiceClient
    subject_timeout_s: float
    answer_timeout_s: float

    @classmethod
    def build(
        cls,
        settings: Settings,
        *,
        kb: ServiceClient | None = None,
        agents: ServiceClient | None = None,
    ) -> PersonCalls:
        """On the settings' kb and agents endpoints; `kb` and `agents` replace them (tests). The subject read is never
        tried again, whichever client it is given."""
        kb = kb or ServiceClient.for_settings(settings, service="platform", audience="kb")
        agents = agents or ServiceClient.for_settings(settings, service="platform", audience="agents")
        agents.retries = 0
        return cls(kb, agents, settings.risk_subject_read_timeout_s, settings.risk_answer_timeout_s)

    @staticmethod
    def _as(person: Person) -> Acting:
        return {
            "headers": {"Authorization": person.authorization, "X-Team-Id": person.team_id},
            "tenant": person.tenant_id,
            "team": person.team_id,
            "token_header": "X-Service-Authorization",
        }

    async def make_base(self, person: Person, body: NewBase) -> None:
        """kb-service's create, as the person. ServiceCallError for its refusal, ServiceUnreachable when it did not
        answer (it may have acted)."""
        await self.kb.post("/v1/knowledge-bases", json=body, **self._as(person))

    async def read_base(self, person: Person, kb_id: str) -> BaseRead | None:
        """One base as the person reads it; None when they cannot (not found, or another team's)."""
        try:
            found = await self.kb.get(f"/v1/knowledge-bases/{segment(kb_id)}", **self._as(person))
        except ServiceCallError as e:
            if e.status == 404:
                return None
            raise
        return BaseRead.model_validate(found)

    async def documents(self, person: Person, kb_id: str, cap: int) -> DocumentsRead:
        """Every document of one base, page by page, as the person lists them, so kb-service decides what they may
        see. Stops at `cap` without loading more. ServiceUnreachable when kb-service did not answer."""
        rows: list[Json] = []
        page = 1
        while True:
            try:
                found = json_object(
                    await self.kb.get(
                        f"/v1/knowledge-bases/{segment(kb_id)}/documents",
                        params={"page": page, "pageSize": DOCUMENTS_PAGE},
                        **self._as(person),
                    )
                )
            except ServiceCallError as e:
                if e.status in (401, 403):
                    return DocumentsRead(None, "refused")
                if e.status == 404:
                    return DocumentsRead(None, "deleted")
                raise
            items = found.get("data")
            rows += [row for item in (items if isinstance(items, list) else []) if (row := json_object(item))]
            if len(rows) > cap:
                return DocumentsRead(None, "too_many")
            if json_object(found.get("pagination")).get("hasNext") is not True:
                return DocumentsRead(rows, "listed")
            page += 1

    async def drop_base(self, person: Person, kb_id: str) -> None:
        await self.kb.delete(f"/v1/knowledge-bases/{segment(kb_id)}", **self._as(person))

    async def answer_over(self, person: Person, kb_ids: list[str], question: str) -> KbAnswer:
        """kb-service's one answer over one or two bases, the first of which it must be able to read (404 otherwise;
        a further one it cannot read is left out of `read`). One attempt; ServiceCallError for its refusal,
        ServiceUnreachable when it did not answer in `answer_timeout_s`."""
        found = await self.kb.post(
            "/v1/knowledge-bases/answers",
            json={"kbIds": kb_ids, "question": question},
            timeout=self.answer_timeout_s,
            **self._as(person),
        )
        return KbAnswer.model_validate(found)

    async def subject(self, person: Person, kind: SubjectKind, subject_id: str) -> Json | None:
        """The agent or workflow as the person reads it in the acting team; None when not found there. Raises what the
        client raises for any other answer."""
        try:
            found = json_object(await self.agents.get(f"/v1/{kind}s/{segment(subject_id)}", **self._as(person)))
        except ServiceCallError as e:
            if e.status == 404:
                return None
            raise
        return found if found and found.get("teamId") in (None, person.team_id) else None

    async def subjects(
        self, person: Person, kind: SubjectKind, *, search: str | None, page: int, page_size: int, ids: list[str]
    ) -> tuple[list[Json], bool]:
        """One page of the team's agents or workflows as the person lists them, by name (`search`), or the ones named
        in `ids`; and whether another page follows. One attempt, a short wait."""
        params: SubjectQuery = {"page": page, "pageSize": page_size}
        if ids:
            params["ids"] = ids
        elif search:
            params["search"] = search
        found = json_object(
            await self.agents.get(f"/v1/{kind}s", params=params, timeout=self.subject_timeout_s, **self._as(person))
        )
        items = found.get("data")
        rows = [row for item in (items if isinstance(items, list) else []) if (row := json_object(item))]
        paging = json_object(found.get("pagination"))
        return rows, not ids and paging.get("hasNext") is True

    async def subject_name(self, person: Person, kind: SubjectKind, subject_id: str) -> SubjectRead:
        """For the hub: one attempt, a short wait. Anything but a not-found (slow, down, refused) leaves the name
        unknown and the subject not removed."""
        try:
            found = json_object(
                await self.agents.get(
                    f"/v1/{kind}s/{segment(subject_id)}", timeout=self.subject_timeout_s, **self._as(person)
                )
            )
        except ServiceCallError as e:
            return SubjectRead(None, e.status == 404)
        except ServiceUnreachable:
            return SubjectRead(None, False)
        if not found or found.get("teamId") not in (None, person.team_id):
            return SubjectRead(None, True)
        name = found.get("name")
        return SubjectRead(str(name) if name is not None else None, False)
