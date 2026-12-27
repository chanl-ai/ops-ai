"""The audit entries of publishing, for every kind of record: a version asked for, decided, taken back and gone live.
Each is written on the connection of the change it records, so neither exists without the other. An entry says who,
which record and which version, with a decision's reason, and never holds the record's content."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, TypedDict, Unpack

import sqlalchemy as sa
from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_store import isolation
from ops_store.audit import record as record_audit
from ops_store.dialect import locked

from .base import metadata
from .outbox import agents_outbox
from .tenancy import current_tenant

if TYPE_CHECKING:
    from .agent_registry import PublishRequestRow

Step = Literal["requested", "approved", "rejected", "returned", "withdrawn"]
SAID: dict[Step, str] = {
    "requested": "Asked to",
    "approved": "Approved the request to",
    "rejected": "Rejected the request to",
    "returned": "Sent back the request to",
    "withdrawn": "Withdrew the request to",
}
PUBLISHED = "publish.published"
# Who a change to a team's Ops Assistant that the platform ships is recorded under.
PLATFORM = "system:ops-assistant"
# Who the install's own changes are recorded under: what it ships was published by nobody, so it leaves no entry.
SHIPPED_BY = frozenset({"seed", PLATFORM})
# Who a request approved with no review is decided by; the entry of what went live names the person who asked.
AUTO_APPROVED_BY = "auto-approve (dev)"
# What each kind of request asks for, in words.
WORDS = {
    "agent": "publish agent {name} v{version}",
    "engine": "publish workflow {name} v{version}",
    "workflow": "publish workflow {name} v{version}",
    "guardrail": "publish guardrail {name} v{version}",
    "skill": "publish skill {name} v{version}",
    "widget": "publish widget {name} v{version}",
    "deployment": "change web chat {name}",
    "tool_module": "publish tool {name} v{version}",
    "tool_access": "give {name} access to a tool",
    "egress_host": "allow calls to {name}",
}
# The key of a request's body that names its record, by kind; a kind left out keeps it under `workflowName`.
NAMED = {
    "agent": "agentName",
    "guardrail": "name",
    "skill": "skillName",
    "widget": "widgetName",
    "deployment": "deploymentName",
    "tool_module": "moduleName",
    "egress_host": "host",
}
# The version of a web chat that follows its agent's newest published one.
LATEST = "latest"
# A target id the audit log holds; a longer one (a host) is named by its request.
MAX_TARGET = 64


def _target(kind: str) -> str:
    return "workflow" if kind == "engine" else kind


async def record_step(
    c: AsyncConnection, step: Step, request: PublishRequestRow, *, by: str, reason: str | None, team: str | None
) -> None:
    """One step of a publish request, on the connection that stores it. The entry is in the log of `team`, else of the
    team the request names, else of the acting team, which decides it as the record's owner."""
    kind, body = request.kind, request.body
    held = team or body.get("teamId") or isolation.team()
    if by in SHIPPED_BY or not held:
        return
    name = str(body.get(NAMED.get(kind, "workflowName")) or request.subject_id)
    version = body.get("moduleVersion") or request.version
    summary = f"{SAID[step]} {WORDS[kind].format(name=name, version=version)}"
    detail: dict[str, JsonValue] = {"name": name, "version": version, "reviewId": request.id}
    await record_audit(
        c,
        agents_outbox,
        tenant_id=current_tenant(),
        team_id=str(held),
        actor=by,
        action=f"publish.{step}",
        target_kind=_target(kind),
        target_id=request.subject_id if len(request.subject_id) <= MAX_TARGET else request.id,
        summary=f"{summary}: {reason}" if reason else summary,
        detail={**detail, "reason": reason} if reason else detail,
    )


async def record_live(
    c: AsyncConnection,
    kind: str,
    record_id: str,
    *,
    name: str,
    team: str | None,
    was: int | None,
    now: int,
    by: str,
    review_id: str | None,
) -> None:
    """A version gone live, on the connection that made it so; none when it was live already. One that needed no review
    names the person who asked for it, whom its request holds."""
    held = team or isolation.team()
    if by == AUTO_APPROVED_BY:
        asked = metadata.tables["registry_publish_requests"]
        mine = sa.and_(asked.c.tenant_id == current_tenant(), asked.c.id == review_id)
        by = str((await c.execute(sa.select(asked.c.requested_by).where(mine))).scalar_one())
    if was == now or by in SHIPPED_BY or not held:
        return
    target = _target(kind)
    await record_audit(
        c,
        agents_outbox,
        tenant_id=current_tenant(),
        team_id=held,
        actor=by,
        action=PUBLISHED,
        target_kind=target,
        target_id=record_id,
        summary=f"Published {target.replace('_', ' ')} {name} v{now}" + (f", which replaced v{was}" if was else ""),
        detail={"name": name, "fromVersion": was, "toVersion": now, "reviewId": review_id},
    )


class Serving(TypedDict):
    """What a web chat serves and to which websites; a version of None follows its agent's newest published one."""

    agent_version: int | None
    origins: list[str]


class ServingChange(TypedDict, total=False):
    """The part of `Serving` a change names."""

    agent_version: int | None
    origins: list[str]


class ServingChat(Serving):
    """A web chat's row, as far as its entry needs."""

    id: str
    team_id: str
    name: str


class HeadChange(TypedDict, total=False):
    """The columns that change with a record's live version, by the tables that have them."""

    updated_at: str
    updated_by: str
    published_loading: str
    status: str
    draft: None


async def record_live_chat(
    c: AsyncConnection, held: ServingChat, changes: ServingChange, *, by: str, review_id: str | None
) -> None:
    """A web chat serving another version, or allowed on other websites, on the connection that made it so; none when
    `changes` leaves both as they were. `held` is its row as it was, locked. The websites are not named: the review
    holds them."""

    def words(version: int | None) -> str:
        return "the latest version" if version is None else f"v{version}"

    was = held["agent_version"]
    now = changes.get("agent_version", was)
    said = [f"serves {words(now)} instead of {words(was)}"] if now != was else []
    if "origins" in changes and changes["origins"] != held["origins"]:
        said.append("allowed on other websites")
    if not said:
        return
    detail: dict[str, JsonValue] = {
        "name": held["name"],
        "fromVersion": was or LATEST,
        "toVersion": now or LATEST,
        "reviewId": review_id,
    }
    await record_audit(
        c,
        agents_outbox,
        tenant_id=current_tenant(),
        team_id=held["team_id"],
        actor=by,
        action=PUBLISHED,
        target_kind="deployment",
        target_id=held["id"],
        summary=f"Changed web chat {held['name']}: {'; '.join(said)}",
        detail=detail,
    )


async def move_live(
    c: AsyncConnection,
    head: sa.Table,
    *key: sa.ColumnElement[bool],
    kind: str,
    version: int,
    by: str,
    review_id: str | None = None,
    name: str | None = None,
    **values: Unpack[HeadChange],
) -> None:
    """Points the record of `head` that `key` names at `version` and records it. `name` is for a table with no name
    of its own. The row is locked first, so two publishes at once take turns and each entry names what it replaced."""
    held = (await c.execute(locked(sa.select(head).where(*key), head))).mappings().one_or_none()
    if held is None:
        return
    await c.execute(head.update().where(*key).values(published_version=version, **values))
    await record_live(
        c,
        kind,
        str(held["id"]),
        name=name or str(held["name"]),
        team=held["team_id"],
        was=held["published_version"],
        now=version,
        by=by,
        review_id=review_id,
    )
