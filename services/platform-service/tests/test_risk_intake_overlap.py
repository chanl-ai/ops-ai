"""An intake whose assessment id is already held where the intake's own look cannot see it (POST
/v1/risk/projects/{id}/assessments), by failure mode: the look for a saved id finds nothing, the insert then meets
the primary key and the intake answers 500 `internal` where the retry rule says it gets the saved one's answer
(200 the same answers, 409 `already_created` other ones). An overlapping retry meets the key the same way. Two
requests of one project are served one after the other (the second one's look runs after the first one saved), so
the clash is made here by an id that another team of the tenant holds, which the look in the acting team never
reads. The platform app, its store and its database are real."""

from __future__ import annotations

import secrets

from .conftest import SignInRig
from .test_risk_assessment import LOWEST

# Fixtures, used by name.
from .test_risk_assessment_form import (  # noqa: F401
    edge,  # pyright: ignore[reportUnusedImport]
    stored,  # pyright: ignore[reportUnusedImport]
)
from .test_risk_projects import PROJECTS, Edge


async def test_an_assessment_id_another_team_holds_is_answered_already_created_and_not_500(
    edge: Edge,  # noqa: F811  (the imported fixture, used by name)
    signin: SignInRig,
) -> None:
    other_team = {**signin.admin, "X-Team-Id": signin.ops_team}
    held = await signin.public.post(
        PROJECTS, json={"name": "Held elsewhere", "kind": "model", "usesAi": True}, headers=other_team
    )
    mine = await signin.public.post(
        PROJECTS, json={"name": "Mine", "kind": "model", "usesAi": True}, headers=signin.admin
    )
    assert (held.status_code, mine.status_code) == (201, 201), (held.text, mine.text)
    body = {"id": f"ra_{secrets.token_hex(6)}", "answers": {**LOWEST, "decides": "customers"}}
    theirs, ours = held.json()["data"]["id"], mine.json()["data"]["id"]
    first = await signin.public.post(f"{PROJECTS}/{theirs}/assessments", json=body, headers=other_team)
    assert first.status_code == 201, first.text
    clash = await signin.public.post(f"{PROJECTS}/{ours}/assessments", json=body, headers=signin.admin)
    # Told apart from a 500 by its code; the answer must not carry the other team's answers or project.
    assert (clash.status_code, clash.json()["error"]["code"]) == (409, "already_created"), clash.text
    assert theirs not in clash.text, clash.text
