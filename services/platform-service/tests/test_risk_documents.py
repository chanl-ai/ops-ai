"""A risk project's required documents (GET /v1/risk/projects/{id}/documents), by failure mode: a project that needs no
personal data given the privacy group, or one that answered yes left without it (D1); a project with no intake given
groups it has not earned (D2); a decided privacy or vendor review leaving its document at Not started, or a rejected
one reading Approved (D3); a document with nothing behind it reading anything but Not started (D4); the hub's document
counts disagreeing with the route for the same project (D5); another team's project not answering 404, or a member
without AI Risk not answering 403 (D6); and the sample install's hub numbers changing (D7).

Pinned here, because the plan does not fix them: the reply is `{groups: [{trigger, documents: [{title, ownerTeam,
status}]}]}`; a group's `trigger` is the words the hub's `documentGroups` already use (Every project, Personal data,
Vendor and cloud, AI and models), in that order; and `status` is `not_started`, `drafting`, `in_review`, `approved` or
`rejected`, `in_review` being a review or sign-off still waiting. Knowledge and agents are faked at the HTTP edge; the
platform app, its store and its database are real."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from .conftest import SignInRig
from .test_risk_projects import (  # pyright: ignore[reportPrivateUsage]
    PROJECTS,
    _body,  # pyright: ignore[reportPrivateUsage]
    _own_team,  # pyright: ignore[reportPrivateUsage]
    sample_on,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
)
from .test_risk_register import _in_security_team  # pyright: ignore[reportPrivateUsage]
from .test_risk_reviews import (  # pyright: ignore[reportPrivateUsage]
    _decide,  # pyright: ignore[reportPrivateUsage]
    _intake,  # pyright: ignore[reportPrivateUsage]
    _latest,  # pyright: ignore[reportPrivateUsage]
    _review,  # pyright: ignore[reportPrivateUsage]
    rig,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
    stored,  # noqa: F401  # pyright: ignore[reportUnusedImport]  (a fixture, used by name)
)

EVERY, PERSONAL, VENDOR, AI = "Every project", "Personal data", "Vendor and cloud", "AI and models"
SAMPLE = Path(__file__).parents[1] / "seed" / "risk-sample.json"


async def _made(signin: SignInRig, name: str, **more: Any) -> dict[str, Any]:
    made = await signin.public.post(PROJECTS, json=_body(name, **more), headers=signin.admin)
    assert made.status_code == 201, made.text
    return made.json()["data"]


async def _groups(signin: SignInRig, project_id: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    r = await signin.public.get(f"{PROJECTS}/{project_id}/documents", headers=headers or signin.admin)
    assert r.status_code == 200, r.text
    return {g["trigger"]: g for g in r.json()["data"]["groups"]}


def _statuses(group: dict[str, Any]) -> set[str]:
    return {d["status"] for d in group["documents"]}


@pytest.mark.usefixtures("rig")
async def test_the_personal_data_group_follows_the_personal_data_answer(signin: SignInRig) -> None:
    no_data, with_data = await _made(signin, "No personal data"), await _made(signin, "Personal data project")
    await _intake(signin, no_data["id"], personalData="no")
    await _intake(signin, with_data["id"], personalData="yes")
    assert PERSONAL not in await _groups(signin, no_data["id"])
    assert PERSONAL in await _groups(signin, with_data["id"])


@pytest.mark.usefixtures("rig")
async def test_a_project_with_no_intake_gets_every_project_and_ai_only_when_it_uses_ai(signin: SignInRig) -> None:
    uses_ai, plain = await _made(signin, "Uses AI"), await _made(signin, "Plain rules", usesAi=False)
    assert list(await _groups(signin, uses_ai["id"])) == [EVERY, AI]
    assert list(await _groups(signin, plain["id"])) == [EVERY]


@pytest.mark.usefixtures("rig")
async def test_a_decided_review_moves_its_document_and_a_rejected_one_is_never_approved(signin: SignInRig) -> None:
    decider = f"other@{signin.zone}"
    await _in_security_team(signin, decider, "admin")
    project = await _made(signin, "Claims triage")
    assessment = await _intake(signin, project["id"], personalData="yes", vendorModel="yes")
    waiting = await _groups(signin, project["id"])
    assert {"in_review"} <= _statuses(waiting[PERSONAL]) and {"in_review"} <= _statuses(waiting[VENDOR]), waiting
    reviews = await _latest(signin, project["id"])
    privacy, vendor = _review(reviews, "privacy"), _review(reviews, "vendor")
    approved = await _decide(signin, privacy["id"], project["id"], assessment["id"], decider)
    rejected = await _decide(signin, vendor["id"], project["id"], assessment["id"], decider, "rejected")
    assert (approved.status_code, rejected.status_code) == (200, 200), (approved.text, rejected.text)
    decided = await _groups(signin, project["id"])
    assert "approved" in _statuses(decided[PERSONAL]), decided[PERSONAL]
    assert "rejected" in _statuses(decided[VENDOR]) and "approved" not in _statuses(decided[VENDOR]), decided[VENDOR]


@pytest.mark.usefixtures("rig")
async def test_a_document_with_nothing_behind_it_reads_not_started_with_a_title_and_an_owner_team(
    signin: SignInRig,
) -> None:
    project = await _made(signin, "Fresh project")
    groups = await _groups(signin, project["id"])
    documents = [d for g in groups.values() for d in g["documents"]]
    assert documents, groups
    assert {d["status"] for d in documents} == {"not_started"}, documents
    assert all(d["title"] and d["ownerTeam"] for d in documents), documents


@pytest.mark.usefixtures("rig")
async def test_the_hubs_document_counts_are_the_routes_documents_counted(signin: SignInRig) -> None:
    decider = f"other@{signin.zone}"
    await _in_security_team(signin, decider, "admin")
    project = await _made(signin, "Claims triage")
    assessment = await _intake(signin, project["id"], personalData="yes")
    privacy = _review(await _latest(signin, project["id"]), "privacy")
    assert (await _decide(signin, privacy["id"], project["id"], assessment["id"], decider)).status_code == 200
    groups = await _groups(signin, project["id"])
    hub = (await signin.public.get(f"{PROJECTS}/{project['id']}/hub", headers=signin.admin)).json()["data"]
    counted = [
        {
            "trigger": t,
            "approved": sum(d["status"] == "approved" for d in g["documents"]),
            "required": len(g["documents"]),
        }
        for t, g in groups.items()
    ]
    assert hub["documentGroups"] == counted, (hub["documentGroups"], counted)
    every = [d for g in groups.values() for d in g["documents"]]
    stats = hub["stats"]
    assert (stats["documentsApproved"], stats["documentsRequired"]) == (
        sum(d["status"] == "approved" for d in every),
        len(every),
    ), stats
    assert (stats["documentsInReview"], stats["documentsDrafting"]) == (
        sum(d["status"] == "in_review" for d in every),
        sum(d["status"] == "drafting" for d in every),
    ), stats


@pytest.mark.usefixtures("rig")
async def test_another_teams_project_answers_404_and_a_member_without_ai_risk_answers_403(signin: SignInRig) -> None:
    project = await _made(signin, "Claims triage")
    other = await _own_team(signin, f"documents-other@{signin.zone}", "admin")
    elsewhere = await signin.public.get(f"{PROJECTS}/{project['id']}/documents", headers=other)
    assert elsewhere.status_code == 404, elsewhere.text
    viewer = await _in_security_team(signin, f"documents-viewer@{signin.zone}", "viewer")
    refused = await signin.public.get(f"{PROJECTS}/{project['id']}/documents", headers=viewer)
    assert refused.status_code == 403, refused.text


@pytest.mark.usefixtures("sample_on")
async def test_a_sample_installs_hub_keeps_the_documents_numbers_of_its_sample_file(signin: SignInRig) -> None:
    projects = json.loads(SAMPLE.read_text(encoding="utf-8"))["projects"]
    seen: dict[str, Any] = {}
    for p in projects:
        hub = (await signin.public.get(f"{PROJECTS}/{p['id']}/hub", headers=signin.admin)).json()["data"]
        stats = hub["stats"]
        seen[p["id"]] = (hub["documentGroups"], stats["documentsApproved"], stats["documentsRequired"])
    expected = {
        p["id"]: (
            p["documentGroups"],
            sum(g["approved"] for g in p["documentGroups"]),
            sum(g["required"] for g in p["documentGroups"]),
        )
        for p in projects
    }
    assert seen == expected
