"""Who owns a base, a source or a document, by name: the owner is stored as a free string (an email, or the user id of a
caller that has none), and the person's name is platform-service's, asked for by the values a page shows.

`PeopleDirectory` is the port; `PlatformPeople` asks `/v1/people-names` with a service token holding `settings:view`,
naming the emails and user ids a page shows. agents-service keeps a cached email-only reader of the same route
(ops_agents.api.people_names) that falls back to the email whenever it cannot tell; this one has to tell "the directory
does not know this person" (a member who has left, shown as "Former member") from "the directory could not answer"
(None, so the stored value is shown), so the two do not share a reader.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, TypeAdapter, ValidationError

from ops_identity import ServiceCallError, ServiceClient, ServiceUnreachable
from ops_service_kit.logging import get_logger

log = get_logger(__name__)

FORMER_MEMBER = "Former member"


class _Person(BaseModel):
    id: str
    email: str
    name: str


PEOPLE = TypeAdapter(list[_Person])


def is_person_key(value: str) -> bool:
    """A stored owner that names a person: an email, or the `usr_` id of a caller that had none. Any other text (a
    team's name typed into the owner field) is shown as written."""
    return "@" in value or value.startswith("usr_")


class PeopleDirectory(Protocol):
    async def names(self, tenant_id: str, keys: set[str]) -> dict[str, str] | None:
        """The display name of each email or user id in `keys` the workspace knows, keyed by the lower-cased email or
        the id; None when the directory cannot answer."""
        ...

    async def user_ids(self, tenant_id: str, emails: set[str]) -> dict[str, str] | None:
        """The user id of each email in `emails` the workspace knows, keyed by the lower-cased email; None when the
        directory cannot answer."""
        ...


class PlatformPeople:
    def __init__(self, platform: ServiceClient) -> None:
        """`platform` calls platform-service as kb-service with `settings:view`; each call names the caller's tenant."""
        self.platform = platform

    async def names(self, tenant_id: str, keys: set[str]) -> dict[str, str] | None:
        rows = await self._people(tenant_id, keys)
        return None if rows is None else {key: p.name for p in rows for key in (p.email.lower(), p.id)}

    async def user_ids(self, tenant_id: str, emails: set[str]) -> dict[str, str] | None:
        rows = await self._people(tenant_id, {e for e in emails if "@" in e})
        return None if rows is None else {p.email.lower(): p.id for p in rows}

    async def _people(self, tenant_id: str, keys: set[str]) -> list[_Person] | None:
        emails = sorted(k.lower() for k in keys if "@" in k)
        ids = sorted(k for k in keys if "@" not in k)
        if not emails and not ids:
            return []
        try:
            return PEOPLE.validate_python(
                await self.platform.get("/v1/people-names", params={"emails": emails, "ids": ids}, tenant=tenant_id)
            )
        except (ServiceCallError, ServiceUnreachable, ValidationError) as e:
            # A reply in a shape this reader does not know is as unanswered as a refused call: the page keeps the
            # stored owner instead of failing.
            log.warning("people_names_unavailable", error=type(e).__name__)
            return None


class StaticPeople:
    """A fixed directory, for tests: `{email or id: name}`; `down` makes it unable to answer."""

    def __init__(self, names: dict[str, str] | None = None, *, down: bool = False) -> None:
        self._names = {_key(k): v for k, v in (names or {}).items()}
        self.down = down

    async def names(self, tenant_id: str, keys: set[str]) -> dict[str, str] | None:
        if self.down:
            return None
        return {_key(k): self._names[_key(k)] for k in keys if _key(k) in self._names}

    async def user_ids(self, tenant_id: str, emails: set[str]) -> dict[str, str] | None:
        """An email's user id is the one `usr_` key sharing its name; a name two ids share places nobody."""
        if self.down:
            return None
        out: dict[str, str] = {}
        for e in emails:
            name = self._names.get(_key(e))
            ids = [k for k, v in self._names.items() if k.startswith("usr_") and v == name]
            if name is not None and len(ids) == 1:
                out[_key(e)] = ids[0]
        return out


def _key(value: str) -> str:
    """An email is matched in any case; an id as written."""
    return value.lower() if "@" in value else value
