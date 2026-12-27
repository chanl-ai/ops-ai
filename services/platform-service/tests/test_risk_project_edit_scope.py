"""The edit's own team scope, with row-level security out of the way: the edit use case run on a store whose
connection is the database's superuser, so no policy hides another team's row and only the edit's queries can. An
admin acting in one team who names another team's project by its id is told it is not found, and that project keeps
its name and revision. The HTTP test of the same refusal (test_risk_project_edit.py) runs as the app's role, where the
team policy alone would refuse it."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from ops_platform.as_person import Person
from ops_platform.risk_lines import BusinessLines
from ops_platform.risk_projects import ProjectCreate, ProjectEdit, RiskProjectEditIn
from ops_platform.store.members import Actor, TeamStore
from ops_platform.store.policies import PolicyStore
from ops_platform.store.risk_projects import RiskProjects
from ops_platform.teams import Members
from ops_service_kit.errors import NotFound
from ops_service_kit.ids import new_id

from .conftest import SignInRig
from .test_risk_projects import (  # pyright: ignore[reportPrivateUsage]
    PROJECTS,
    Edge,
    FakeAgents,
    FakeKnowledge,
    _body,  # pyright: ignore[reportPrivateUsage]
    _wire,  # pyright: ignore[reportPrivateUsage]
)


class _ServiceRoleProjects(RiskProjects):
    # No role to switch to: transactions run as the engine's login, the superuser, which row-level security skips.
    role = None


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> None:
    # Set before the rig builds its app, which reads both once.
    monkeypatch.setenv("OPS_FLAGS", '["risk_area"]')
    monkeypatch.setenv("OPS_RISK_SOURCE", "stored")


@pytest.fixture
def edge(stored: None, signin: SignInRig) -> Edge:
    return _wire(signin, FakeKnowledge(), FakeAgents())


async def _row(signin: SignInRig, project_id: str) -> tuple[str, int]:
    async with signin.engine.connect() as c:
        found = await c.execute(sa.text("SELECT name, revision FROM risk_projects WHERE id = :id"), {"id": project_id})
        name, revision = found.one()
    return str(name), int(revision)


@pytest.mark.postgresql_only("SQL Server's security policy applies to every login, so row security cannot be left off")
async def test_an_admin_of_another_team_is_told_not_found_and_the_project_is_unchanged_without_row_security(
    edge: Edge, signin: SignInRig
) -> None:
    # Team B is the rig's security team, where the admin saves the project; team A is the ops team, where the same
    # person is an admin too, so nothing but the team scope stands between them and the row.
    made = await signin.public.post(PROJECTS, json=_body("Claims triage model"), headers=signin.admin)
    assert made.status_code == 201, made.text
    project = made.json()["data"]
    before = await _row(signin, project["id"])
    assert before == ("Claims triage model", 0), before
    me = (await signin.public.get("/v1/me", headers=signin.admin)).json()["data"]["user"]["id"]

    people = Members(TeamStore(signin.app_engine))
    policies = PolicyStore(signin.app_engine)
    creating = ProjectCreate(
        _ServiceRoleProjects(signin.engine), policies, BusinessLines(policies, people), people, stored=True
    )
    actor = Actor(tenant_id=signin.tenant, team_id=signin.ops_team, user_id=me, request_id=new_id("req"))
    person = Person(signin.admin["Authorization"], signin.tenant, signin.ops_team)
    body = RiskProjectEditIn(revision=project["revision"], name="Taken over")

    with pytest.raises(NotFound):
        await ProjectEdit(creating).edit(actor, person, lambda: signin.app.state.risk_calls, project["id"], body)
    assert await _row(signin, project["id"]) == before
