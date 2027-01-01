"""The words a person adds to their running reply: who may, and whether they still may. No reply takes them yet."""

from __future__ import annotations

from ops_identity.client import may_now
from ops_service_kit.errors import NotFound

from ..activities.catalog import AgentDefinition
from ..domain.turn_person import Principal
from ..store.graphs import StoredThread
from ..store.waiting_words import same_person
from .agent_calls import reply_team
from .auth import person_email
from .deps import Runtime


def takes_words(me: Principal, row: StoredThread, agent: AgentDefinition) -> bool:
    """Whether the reply `me` asks `agent` for in the conversation `row` takes words while it is written: a chat's,
    asked by the signed-in person it belongs to. The conversation of a schedule, a workflow step, a helper or an API
    key is no chat. An embedded page's and a test's take none, and neither does one whose agent may hand the reply to
    another."""
    meta, asker = row.meta_object(), person_email(me)
    if not meta.get("chat") or meta.get("deploymentId") or meta.get("test") or meta.get("hidden") or agent.handoffs:
        return False
    # The policy that keeps a chat to its owner can be off, so the asker may be a teammate.
    return same_person(row.owner, asker)


async def may_use_agent(rt: Runtime, row: StoredThread) -> bool | None:
    """Whether the person of the conversation `row` may use its agent at this moment, as sending a message there would
    ask (`require_reply_use`); None when that is not known. The workspace, the person and the agent are the stored
    conversation's, never a caller's. An agent that is not found is not known either; any other failure to find its
    team is raised, and the kernel then lets the words wait."""
    try:
        team = await reply_team(rt, row.meta_object(), row.team_id)
    except NotFound:
        return None
    if row.owner is None or team is None:
        return None
    return await may_now(
        rt.access,
        tenant=row.tenant_id,
        team=team,
        email=row.owner,
        area="chat",
        action="run",
        timeout=rt.settings.right_check_wait_seconds,
    )
