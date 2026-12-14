"""A team's business lines: the list New project picks from and the Portfolio groups by. They are the team's part of the
`riskBusinessLines` policy, so Settings, AI Risk and these routes write the same value. Reading needs the area's own
cell (the route's gate); adding one also needs `team.manage`, as any change to a team's settings does. The add is
written only when the team's list still holds what it read, so two people adding at once both keep their line.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from pydantic import Field

from ops_service_kit.errors import Conflict, ValidationFailed
from ops_service_kit.http import In, Out

from .store.members import Actor
from .store.policies import Expect, PolicyChanged, PolicyStore
from .teams import Members

KEY = "riskBusinessLines"
MOST = 50
TRIES = 3


class BusinessLinesOut(Out):
    data: list[str]


class BusinessLineIn(In):
    name: str = Field(min_length=1, max_length=80)


def team_part(values: Mapping[str, Any], team_id: str) -> Any:
    """The team's part of the policy's value, which holds every team's list by team id; None when it set nothing."""
    held: Any = values.get(KEY)
    return cast(dict[str, Any], held).get(team_id) if isinstance(held, dict) else None


def team_lines(values: Mapping[str, Any], team_id: str) -> list[str]:
    mine = team_part(values, team_id)
    return [str(x) for x in cast(list[Any], mine)] if isinstance(mine, list) else []


@dataclass
class BusinessLines:
    policies: PolicyStore
    people: Members

    async def list(self, actor: Actor) -> BusinessLinesOut:
        return BusinessLinesOut(data=team_lines(await self.policies.values(actor.tenant_id), actor.team_id))

    async def add(self, actor: Actor, name: str) -> tuple[int, BusinessLinesOut]:
        """201 with the team's lines when the name was added; 200 when the team already has it (any case)."""
        await self.people.require_admin(actor, "team", "manage", in_team=True)
        name = " ".join(name.split())
        if not name:
            raise ValidationFailed("name: write the business line's name.", details={"field": "name"})
        for _ in range(TRIES):
            values = await self.policies.values(actor.tenant_id)
            lines = team_lines(values, actor.team_id)
            if any(line.casefold() == name.casefold() for line in lines):
                return 200, BusinessLinesOut(data=lines)
            if len(lines) >= MOST:
                raise Conflict(f"This team has {MOST} business lines, the most it can keep.", code="too_many_lines")
            # The team's part exactly as read (None when the team never set one), which the guarded write compares.
            held = team_part(values, actor.team_id)
            try:
                await self.policies.set(
                    actor.tenant_id,
                    KEY,
                    [*lines, name],
                    by=actor.user_id,
                    request_id=actor.request_id,
                    team_id=actor.team_id,
                    only_if=Expect(held),
                )
            except PolicyChanged:
                continue
            return 201, BusinessLinesOut(data=[*lines, name])
        raise Conflict("The business lines changed while this one was added. Try again.", code="lines_changed")
