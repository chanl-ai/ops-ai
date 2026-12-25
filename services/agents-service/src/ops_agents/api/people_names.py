"""People's display names for lists that say who did something: startedBy on a run, actor on an Activity row.
Runs and records keep a person's email; their name is platform-service's, asked for by the emails a page shows and
kept a minute per tenant; an email whose name cannot be read is shown as the email.

`PlatformTeamPeople` reads who is in a team, for an agent's owner and sponsor."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import cast

from ops_contracts.people import TeamPeople, TeamPerson
from ops_identity import ServiceCallError, ServiceClient, ServiceUnreachable
from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger

from ..store.tenancy import current_tenant

log = get_logger("ops_agents.people_names")

CACHE_SECONDS = 60.0


class PlatformPeopleNames:
    def __init__(self, platform: ServiceClient | None, clock: Callable[[], float] = time.monotonic) -> None:
        self.platform, self.clock = platform, clock
        # Per tenant: the names read, every email asked for (named or not, so an unknown address is not asked again
        # on each page), and when the minute began.
        self.cached: dict[str, tuple[dict[str, str], set[str], float]] = {}

    async def names(self, emails: set[str]) -> dict[str, str]:
        """The display name of each email the workspace knows; emails not asked for in the last minute are read."""
        if self.platform is None or not emails:
            return {}
        tenant = current_tenant()
        hit = self.cached.get(tenant)
        if hit is None or self.clock() - hit[2] >= CACHE_SECONDS:
            hit = (dict[str, str](), set[str](), self.clock())
            self.cached[tenant] = hit
        known, asked, _ = hit
        missing = sorted({e.lower() for e in emails} - asked)
        if missing:
            try:
                rows = cast(list[Json], await self.platform.get("/v1/people-names", params={"emails": missing}) or [])
            except (ServiceCallError, ServiceUnreachable) as e:
                log.warning("people's names unread; showing their emails", extra={"error": str(e)})
            else:
                known.update({str(r["email"]).lower(): str(r["name"]) for r in rows})
                asked.update(missing)
        return {e: known[e.lower()] for e in emails if e.lower() in known}


class PeopleUnread(Exception):
    """platform-service did not answer who is in the team."""


class PlatformTeamPeople:
    """A team's active members and admins, by email. A page reads the copy kept a minute (`kept`); a write and the
    publish gate ask each time (`live`), since someone may have left the team since."""

    def __init__(self, platform: ServiceClient | None, clock: Callable[[], float] = time.monotonic) -> None:
        self.platform, self.clock = platform, clock
        # Per tenant and team: each email asked for, with the member it named or None, and when the minute began.
        self.cached: dict[tuple[str, str], tuple[dict[str, TeamPerson | None], float]] = {}

    async def live(self, team_id: str, emails: set[str]) -> TeamPeople:
        """Of `emails`, the active members of the team, and every admin of it.

        Raises:
            PeopleUnread: when platform-service cannot answer, or this process has no key to ask it with.
        """
        if self.platform is None:
            raise PeopleUnread("no service signing key to read platform-service with")
        asked = sorted({e.lower() for e in emails})
        try:
            reply = await self.platform.get("/v1/team-people", params={"teamId": team_id, "emails": asked})
        except (ServiceCallError, ServiceUnreachable) as e:
            raise PeopleUnread(str(e)) from e
        found = TeamPeople.model_validate(reply)
        members = {p.email.lower(): p for p in found.people}
        self._kept(team_id).update({e: members.get(e) for e in asked})
        return found

    async def kept(self, team_id: str, emails: set[str]) -> dict[str, TeamPerson] | None:
        """The active members among `emails` (lower case), as read in the last minute; None when they could not be
        read."""
        wanted = {e.lower() for e in emails}
        known = self._kept(team_id)
        if missing := wanted - known.keys():
            try:
                await self.live(team_id, missing)
            except PeopleUnread as e:
                log.warning("team people unread; showing their emails", extra={"error": str(e)})
                return None
            known = {**known, **self._kept(team_id)}
        return {e: p for e in wanted if (p := known.get(e)) is not None}

    def _kept(self, team_id: str) -> dict[str, TeamPerson | None]:
        key = (current_tenant(), team_id)
        hit = self.cached.get(key)
        if hit is None or self.clock() - hit[1] >= CACHE_SECONDS:
            hit = (dict[str, TeamPerson | None](), self.clock())
            self.cached[key] = hit
        return hit[0]
