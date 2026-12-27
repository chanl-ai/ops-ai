"""The New project picker's choices: the team's agents and workflows in one searched list, each marked when a risk
project already stands for it, so the person is not refused after filling the form.

Both lists are read from agents-service as the person (their team, their cells), half a page each, and the projects
holding any of them are read in one statement. A page number is the cursor; another page follows while either list
came back full. A choice's id is `agent:<id>` or `workflow:<id>`, since one list cannot draw group headings.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ops_identity.client import ServiceCallError, ServiceUnreachable
from ops_service_kit.errors import Conflict, ServiceUnavailable
from ops_service_kit.http import Out

from .as_person import Person, PersonCalls, SubjectKind
from .store.members import Actor
from .store.risk_projects import RiskProjects

KINDS: tuple[SubjectKind, ...] = ("agent", "workflow")
HINT = {"agent": "Agent", "workflow": "Workflow"}


class SubjectOption(Out):
    id: str
    label: str
    hint: str
    # Why it cannot be picked: the project that already stands for it. None when it is free.
    disabled: str | None = None


class SubjectOptions(Out):
    data: list[SubjectOption]
    next_cursor: str | None


@dataclass
class SubjectPicker:
    store: RiskProjects
    stored: bool

    async def options(
        self,
        actor: Actor,
        person: Person,
        calls_of: Callable[[], PersonCalls],
        *,
        search: str | None,
        cursor: str | None,
        limit: int,
        ids: list[str],
    ) -> SubjectOptions:
        if not self.stored:
            raise Conflict("Projects are not saved while AI Risk shows sample data.", code="sample_source")
        # Built after the sample check: a sample install may name no agents or kb endpoint.
        calls = calls_of()
        page = int(cursor) if cursor and cursor.isdigit() and int(cursor) > 0 else 1
        half = max(1, -(-limit // 2))
        found: list[tuple[str, str, str]] = []
        more = False
        for kind in KINDS:
            wanted = [i.split(":", 1)[1] for i in ids if i.startswith(f"{kind}:")]
            if ids and not wanted:
                continue
            try:
                rows, full = await calls.subjects(person, kind, search=search, page=page, page_size=half, ids=wanted)
            except (ServiceUnreachable, ServiceCallError) as e:
                raise ServiceUnavailable(
                    "Agents and workflows could not be listed because Agents did not answer. Try again in a minute.",
                    code="agents_unavailable",
                ) from e
            found += [(kind, str(r["id"]), str(r.get("name") or r["id"])) for r in rows if r.get("id")]
            more = more or full
        held = await self.store.holding(actor.tenant_id, actor.team_id, [(k, i) for k, i, _ in found])
        data = [
            SubjectOption(
                id=f"{kind}:{sid}",
                label=name,
                hint=HINT[kind],
                disabled=f"Already a project: {held[(kind, sid)][1]}" if (kind, sid) in held else None,
            )
            for kind, sid, name in found
        ]
        return SubjectOptions(data=data, next_cursor=str(page + 1) if more else None)
