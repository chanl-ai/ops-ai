"""The people of a team as platform-service answers another service that keeps a person on a team's record.

platform-service builds the reply from its memberships; agents-service reads it to name an agent's owner and sponsor
and to refuse a person who is not in the team.
"""

from __future__ import annotations

from .wire import ReplyShape, ServiceShape


# Not a `ServiceShape` itself, only part of one: the shared-shape scan compares field names, and a public reply that
# names a person with their role (an agent's owner) would read as this shape declared twice.
class TeamPerson(ReplyShape):
    """An active member of the team."""

    email: str
    name: str
    # Their membership role in the team, as the members list sends it.
    role: str
    # Whether they are one of the team's admins, as the team's admin count reads it.
    admin: bool


# Part of one too: any reply with an email, a name and one more field would read as this shape declared twice.
class TeamAdminName(ReplyShape):
    """An admin of the team."""

    email: str
    name: str


class TeamPeople(ServiceShape):
    """Who may be named on a team's record, and the team's admins."""

    # Of the people asked for, the active members of the team.
    people: list[TeamPerson]
    # Every active admin of the team, asked for or not.
    admins: list[TeamAdminName]
