"""platform-service's calls to kb-service and agents-service made as the person who asked, for saved risk projects.

The person's own sign-in and the team the platform resolved for the request (never the raw header, which a person
with one team does not send) are forwarded, so the callee decides as that person: their team, their cells, the
readable check. The service token rides beside them in `X-Service-Authorization`, with no scopes; neither callee reads
it on these routes, so it decides nothing. Sign-in tokens name kb and agents as audiences (`platform_audiences`), so
the forwarded sign-in is valid there.

A write is never tried again (`ServiceClient`), since the callee may have acted. The subject read makes one attempt
with the wait `risk_subject_read_timeout_s`, so a slow agents-service delays a hub by at most that.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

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


@dataclass
class PersonCalls:
    kb: ServiceClient
    agents: ServiceClient
    subject_timeout_s: float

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
        return cls(kb, agents, settings.risk_subject_read_timeout_s)

    @staticmethod
    def _as(person: Person) -> dict[str, Any]:
        return {
            "headers": {"Authorization": person.authorization, "X-Team-Id": person.team_id},
            "tenant": person.tenant_id,
            "team": person.team_id,
            "token_header": "X-Service-Authorization",
        }

    async def make_base(self, person: Person, body: dict[str, Any]) -> Any:
        """kb-service's create, as the person. ServiceCallError for its refusal, ServiceUnreachable when it did not
        answer (it may have acted)."""
        return await self.kb.post("/v1/knowledge-bases", json=body, **self._as(person))

    async def read_base(self, person: Person, kb_id: str) -> Any | None:
        """One base as the person reads it; None when they cannot (not found, or another team's)."""
        try:
            return await self.kb.get(f"/v1/knowledge-bases/{segment(kb_id)}", **self._as(person))
        except ServiceCallError as e:
            if e.status == 404:
                return None
            raise

    async def drop_base(self, person: Person, kb_id: str) -> None:
        await self.kb.delete(f"/v1/knowledge-bases/{segment(kb_id)}", **self._as(person))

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
