"""Whether an agent may publish with the owner it has: one more rule in the publish gate, read by the publish check, the
publish request and an approval. The team's ownerRequired policy is read live, as evalsRequired is, for the team that
owns the agent. With it on, an agent needs an owner who is an active member of that team. A policy that cannot be read
holds the request for a reviewer, as an unread evalsRequired does, and refuses the approval while it stays unread.

The platform's own changes to an agent (a seed update, an app turned on) are not a person's publish and are not held
to it: their review request carries `agent_registry.PLATFORM_CHANGE`, which the approval reads."""

from __future__ import annotations

from ops_service_kit.http import Json

from ..store.agent_registry import AgentRow
from .deps import Runtime
from .people_names import PeopleUnread
from .platform_policies import team_switch

REQUIRED_KEY = "ownerRequired"
SETTING_UNREAD = "owner_setting_unread"
MISSING = "This agent has no owner. Set an owner to publish."
LEFT = "This agent's owner has left the team. Set a new owner to publish."
UNREAD = "The team's owner setting could not be read just now; try the publish again in a moment."


async def problems(rt: Runtime, row: AgentRow) -> list[Json]:
    """The owner problem (a `PublishBlocker` row) that stops the agent from publishing; none while its team does not
    ask for an owner."""
    required = await team_switch(rt.policies, REQUIRED_KEY, row.team_id)
    if required is None:
        return [{"kind": SETTING_UNREAD, "message": UNREAD}]
    if not required:
        return []
    if row.owner_email is None:
        return [{"kind": "owner_missing", "message": MISSING}]
    if rt.team_people is None:
        return [{"kind": SETTING_UNREAD, "message": UNREAD}]
    try:
        found = await rt.team_people.live(row.team_id, {row.owner_email})
    except PeopleUnread:
        return [{"kind": SETTING_UNREAD, "message": UNREAD}]
    if not found.people:
        return [{"kind": "owner_left", "message": LEFT}]
    return []
