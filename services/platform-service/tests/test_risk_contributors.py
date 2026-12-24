"""Who may work on one risk project's knowledge, by failure mode: a project's base made open to the whole team, or
without the chosen contributors or its owner, so a contributor cannot reach it and the owner is locked out of it; and
the built-in Project contributor role missing, or holding a risk cell, so a person given it for one project's base
also opens the risk routes. Knowledge is faked at the HTTP edge; the platform app, its store and its database are
real."""

from __future__ import annotations

import base64
import json
from typing import Any

from .conftest import SignInRig
from .test_risk_projects import PROJECTS, _body  # pyright: ignore[reportPrivateUsage]
from .test_risk_register import (  # pyright: ignore[reportPrivateUsage]
    _in_security_team,  # pyright: ignore[reportPrivateUsage]
    _project,  # pyright: ignore[reportPrivateUsage]
    rig,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
    stored,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
)


def _user_id(headers: dict[str, str]) -> str:
    """The `sub` of a bearer token, as the person's id in the base's member list."""
    payload = headers["Authorization"].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"]


async def test_a_new_risk_projects_base_is_named_with_its_owner_and_the_chosen_contributors(
    rig: Any,  # noqa: F811
    signin: SignInRig,
) -> None:
    helper = await _in_security_team(signin, f"risk-helper@{signin.zone}", "viewer")
    asked = [{"userId": _user_id(helper), "level": "viewer"}]
    made = await signin.public.post(PROJECTS, json=_body("Vendor review", contributors=asked), headers=signin.admin)
    assert made.status_code == 201, made.text
    [base] = rig.kb.bases.values()
    members = base["access"]["members"]
    assert members["mode"] == "named", members
    assert sorted((p["id"], p["level"]) for p in members["principals"]) == sorted(
        [(_user_id(signin.admin), "owner"), (_user_id(helper), "viewer")]
    ), members


async def test_the_project_contributor_role_holds_knowledge_and_files_and_no_risk_cell(
    rig: Any,  # noqa: F811
    signin: SignInRig,
) -> None:
    project = await _project(signin, "Claims triage")
    role = await signin.public.get("/v1/roles/project_contributor", headers=signin.admin)
    assert role.status_code == 200, role.text
    areas = {p["area"] for p in role.json()["data"]["permissions"]}
    assert {"knowledge", "files"} <= areas and "risk" not in areas, sorted(areas)
    holder = await _in_security_team(signin, f"risk-contrib@{signin.zone}", "viewer", "project_contributor")
    routes = [f"{PROJECTS}/{project['id']}/risks", f"{PROJECTS}/{project['id']}/assessments", "/v1/risk/portfolio"]
    seen = [(await signin.public.get(p, headers=holder)).status_code for p in routes]
    assert seen == [403, 403, 403], seen
