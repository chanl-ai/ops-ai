"""Who answers for an agent and the class of data it works with: the `governance` block of the agent's reply, what a
new agent starts with, and the checks of `PUT /v1/agents/{id}/governance`.

The owner, the sponsor and the declared class are kept on the agent's row, never in a version, so changing them saves
no draft. People come from platform-service (`people_names.PlatformTeamPeople`), the tools' classes from tools-service's
directory. Neither is asked here with a transaction of this module's open."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Final, Literal, cast

from ops_access.check import DEFAULT as ACCESS
from ops_contracts.data_class import DataClass, below, highest, is_data_class
from ops_contracts.people import TeamPerson
from ops_service_kit.errors import ServiceUnavailable, Unprocessable
from ops_service_kit.http import Json, JsonValue

from ..activities.tool_directory import ToolsUnavailable
from ..store.agent_registry import AgentRow, GovernanceField
from .agent_registry import registry
from .auth import Principal, caller_of
from .deps import Runtime
from .people_names import PeopleUnread
from .routers.tool_catalog import ToolRows, directory_tools
from .schemas import Governance, GovernanceDataClass, GovernanceIn, GovernancePerson
from .team_names import team_name

NOT_TOOLS: Final = ("workflow:", "agent:")
PEOPLE_FIELDS: Final[tuple[Literal["owner", "sponsor"], ...]] = ("owner", "sponsor")

People = Mapping[str, TeamPerson]


def may_see_people(me: Principal, team: str | None) -> bool:
    """Whether the caller reads who is in the agent's team (`access.view`); without it a person shows as a role."""
    return ACCESS.may(caller_of(me), "access", "view", team=team or None, what="the team's people")


def data_class_of(tool_ids: Iterable[str], directory: ToolRows | None, declared: object) -> GovernanceDataClass:
    """The agent's effective class: the higher of what a builder declared and what its tools declare. A grant that
    declares none (a workflow, an agent, a tool no longer offered, a tool of no module) is listed as not counted, and
    a class nobody can tell is `unknown`, never public. `directory` is None when tools-service could not answer."""
    held = declared if is_data_class(declared) else None
    granted = list(dict.fromkeys(tool_ids))
    if directory is None:
        # Which of the tools declare a class is not known, so only the grants that never do are listed.
        never = [t for t in granted if t.startswith(NOT_TOOLS)]
        return GovernanceDataClass(
            value=None, status="unknown", declared=held, from_tools=None, tools_unread=True, not_counted=never
        )
    classes = {t["id"]: t.get("dataClass") for t in directory}
    from_tools = highest(classes.get(t) for t in granted)
    status: Literal["declared", "from_tools", "unknown", "not_set"]
    if from_tools is not None and (held is None or not below(from_tools, held)):
        status = "from_tools"
    elif held is not None:
        status = "declared"
    else:
        status = "unknown" if granted else "not_set"
    return GovernanceDataClass(
        value=highest((held, from_tools)),
        status=status,
        declared=held,
        from_tools=from_tools,
        tools_unread=False,
        not_counted=[t for t in granted if classes.get(t) is None],
    )


def _person(email: JsonValue, people: People | None, *, named: bool) -> GovernancePerson | None:
    if not email:
        return None
    found = people.get(str(email).lower()) if people is not None else None
    return GovernancePerson(
        email=str(email) if named else None,
        name=found.name if named and found is not None else None,
        role=found.role if found is not None else None,
        admin=found is not None and found.admin,
        in_team=None if people is None else found is not None,
    )


def governance_view(
    me: Principal, row: Mapping[str, JsonValue], tool_ids: list[str], directory: ToolRows | None, people: People | None
) -> Json:
    """The reply's `governance` from the agent's row. `people` is None when platform-service was not asked (a list
    row) or could not answer: the people then show as the row holds them, with no name, and `inTeam` null."""
    named = may_see_people(me, cast(str | None, row["team_id"]))
    view = Governance(
        owner=_person(row["owner_email"], people, named=named),
        sponsor=_person(row["sponsor_email"], people, named=named),
        data_class=data_class_of(tool_ids, directory, row["declared_data_class"]),
    )
    return view.model_dump(by_alias=True)


async def governance_of(
    rt: Runtime, me: Principal, row: AgentRow, tool_ids: list[str], directory: ToolRows | None
) -> Json:
    """`governance_view` with the people's names and membership; asks platform-service, so call it with nothing open."""
    emails = {e for e in (row.owner_email, row.sponsor_email) if e}
    people = await rt.team_people.kept(row.team_id, emails) if rt.team_people is not None and row.team_id else None
    return governance_view(me, row.model_dump(), tool_ids, directory, people)


def exported_governance(me: Principal, row: AgentRow, tool_ids: list[str], directory: ToolRows | None) -> Json:
    """The read-only block an exported spec carries: the people as the row holds them, left out for a caller who may
    not read the team's people, and the effective class."""
    people: Json = {"owner": row.owner_email, "sponsor": row.sponsor_email}
    value = data_class_of(tool_ids, directory, row.declared_data_class).value
    return {**(people if may_see_people(me, row.team_id) else {}), "dataClass": value}


async def starting_people(rt: Runtime, me: Principal, team: str) -> tuple[str | None, str | None]:
    """A new agent's owner and sponsor: the person who makes it, themselves or through a service that acts for them,
    when they are an active member of its team (an admin may make one in a team they are not in), and the team's admin
    when it has exactly one. An agent no person makes has neither, and neither is set while who is in the team cannot
    be read."""
    if (caller_of(me).kind != "person" and not me.for_person) or rt.team_people is None:
        return None, None
    try:
        found = await rt.team_people.live(team, {me.email.strip()} - {""})
    except PeopleUnread:
        return None, None
    owner = found.people[0].email.lower() if found.people else None
    return owner, found.admins[0].email.lower() if len(found.admins) == 1 else None


def _unavailable(what: str) -> ServiceUnavailable:
    return ServiceUnavailable(f"{what}, so nothing was saved; try again shortly.", code="dependency_unavailable")


async def _require_members(rt: Runtime, team: str, named: dict[str, str]) -> None:
    """Refuses unless each person of `named` (field to email) is an active member of `team`, read live."""
    if not named:
        return
    down = "Who is in the team cannot be read just now"
    if rt.team_people is None:
        raise _unavailable(down)
    try:
        found = await rt.team_people.live(team, set(named.values()))
    except PeopleUnread as exc:
        raise _unavailable(down) from exc
    members = {p.email.lower() for p in found.people}
    outside = {f: e for f, e in named.items() if e not in members}
    if outside:
        who = " and ".join(dict.fromkeys(outside.values()))
        where = (await team_name(rt, team))["teamName"] or team
        raise Unprocessable(
            f"{who} {'is' if len(set(outside.values())) == 1 else 'are'} not in {where}. The {' and '.join(outside)} "
            "must be an active member of the agent's team.",
            code="not_in_team",
            details={"teamId": team, "people": [{"field": f, "email": e} for f, e in outside.items()]},
        )


async def _require_not_below_tools(rt: Runtime, row: AgentRow, wanted: DataClass) -> None:
    try:
        directory = await directory_tools(rt, fresh=True)
    except ToolsUnavailable as exc:
        raise _unavailable("The classes of the agent's tools cannot be read just now") from exc
    spec = (await registry(rt).version(row.id, row.version)).spec
    lowest = data_class_of(cast(list[str], spec.get("toolIds") or []), directory, None).from_tools
    if lowest is not None and below(wanted, lowest):
        raise Unprocessable(
            f"This agent's tools work with {lowest} data, so its data class cannot be {wanted}. "
            f"Choose {lowest} or higher.",
            code="class_below_tools",
            details={"minimum": lowest},
        )


async def checked_changes(
    rt: Runtime, me: Principal, row: AgentRow, body: GovernanceIn
) -> dict[GovernanceField, str | None]:
    """What the body changes, once every check passes: a field left out is not in it, and null clears one."""
    changes: dict[GovernanceField, str | None] = {}
    named: dict[str, str] = {}
    people = {"owner": body.owner, "sponsor": body.sponsor}
    for field in PEOPLE_FIELDS:
        if field in body.model_fields_set:
            email = people[field]
            changes[field] = email
            if email is not None:
                named[field] = email
    await _require_members(rt, row.team_id or me.team_id, named)
    if "data_class" in body.model_fields_set:
        if body.data_class is not None:
            await _require_not_below_tools(rt, row, body.data_class)
        changes["dataClass"] = body.data_class
    return changes
